"""/documents on the knowledge service: console identity + a separate write bearer, quarantine until approved, hostile files refused."""
import asyncio
import base64
import io
import json
import os
import re
import stat
import zipfile
from pathlib import Path

import httpx
import pytest
from knowledge_fakes import FakeEmbedder, count_words, write

from synapse.knowledge import docstore
from synapse.knowledge.app import create_app
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus
from synapse.tls.asgi import PolicyMiddleware
from synapse.tls.policies import KNOWLEDGE

TOKEN, READ = "w" * 48, "r" * 48
GOOD = "# Wire fees\n\nAn outbound wire costs forty two pounds exactly.\n"


class Peer:
    def __init__(self, app, peer):
        self.app, self.peer = app, peer

    async def __call__(self, scope, receive, send):
        scope.setdefault("state", {})["peer"] = self.peer
        await self.app(scope, receive, send)


class State:
    def get_state(self, call_id, token, caller_sid=""):
        return {"state": "verified"}


def b64(b: bytes | str) -> str:
    return base64.b64encode(b.encode() if isinstance(b, str) else b).decode()


def build(tmp_path, write_token=TOKEN, fail_rebuild=False):
    bank, drafts, approved, withdrawn = tmp_path / "bank", tmp_path / "data" / "drafts", tmp_path / "data" / "approved", tmp_path / "data" / "withdrawn"
    bank.mkdir()
    write(bank, "bank-doc", "public", "# Bank doc\nThe monthly fee is five pounds.")
    store = DocStore(bank, drafts, approved, withdrawn)

    ready, broken = [], []   # append to broken to fail the next rebuilds after setup (a callable entry runs first)

    def rebuild():
        if (fail_rebuild and ready) or broken:
            for f in broken:
                f() if callable(f) else None
            raise RuntimeError("boom")
        return Index.build(load_corpus(bank, count_words, max_tokens=1000, extra=approved), FakeEmbedder())

    first = rebuild()
    ready.append(1)
    app = create_app(index=first, callstate=State(), read_token=READ, write_token=write_token, docstore=store, rebuild=rebuild,
                     answer_log=__import__("synapse.knowledge.answerlog", fromlist=["AnswerLog"]).AnswerLog(tmp_path / "a.db"))
    guarded = PolicyMiddleware(app, KNOWLEDGE)

    def call(method, path, peer="console", bearer=TOKEN, json_body=None, **kw):
        headers = {**({"Authorization": f"Bearer {bearer}"} if bearer is not None else {}), **kw.pop("headers", {})}
        if json_body is not None:
            kw["content"], headers["Content-Type"] = json.dumps(json_body), "application/json"
        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=Peer(guarded, peer)), base_url="http://k") as c:
                return await c.request(method, path, headers=headers, **kw)
        return asyncio.run(go())

    def up(name="wire-fees.md", content=GOOD, audience="verified", **kw):
        return call("POST", "/documents", json_body={"filename": name, "content_b64": b64(content), "audience": audience}, **kw)

    def search(q):
        r = call("POST", "/search", peer="agent", bearer="callbearer", json_body={"call_id": "c1", "query": q, "tier": "verified"})
        return [p["document"] for p in r.json()["passages"]]

    call.up, call.search, call.drafts, call.approved, call.bank, call.root = up, search, drafts, approved, bank, tmp_path
    call.withdrawn, call.broken, call.store = withdrawn, broken, store
    return call


@pytest.fixture
def env(tmp_path):
    return build(tmp_path)


# ---- who may call ----------------------------------------------------------------------------------------------

ROUTES = [("GET", "/documents"), ("GET", "/documents/wire-fees"), ("POST", "/documents"), ("POST", "/documents/wire-fees/approve"), ("DELETE", "/documents/wire-fees"),
          ("POST", "/documents/wire-fees/withdraw")]


@pytest.mark.parametrize("peer", ["agent", "callstate", "memory", "studio", "knowledge", "retention", "observer", "browser", "e2e", None])
@pytest.mark.parametrize("method,path", ROUTES)
def test_only_the_console_identity(env, peer, method, path):
    r = env(method, path, peer=peer, json_body={})
    assert r.status_code == 403 and r.json() == {"detail": "identity not allowed"}


def test_the_policy_table_is_console_only():
    for k in ("GET /documents", "GET /documents/{doc_id}", "POST /documents", "POST /documents/{doc_id}/approve", "DELETE /documents/{doc_id}",
              "POST /documents/{doc_id}/withdraw"):
        assert KNOWLEDGE[k] == frozenset({"console"})


@pytest.mark.parametrize("method,path", ROUTES)
def test_bearer_is_required_and_uniform(env, method, path):
    outcomes = {(env(method, path, bearer=b, json_body={}).status_code) for b in (None, "", "x" * 48, READ, TOKEN + "x", "Bearer", "z" * 5000)}
    assert outcomes == {403}   # the read token is not the write token
    assert env(method, path, bearer=READ, json_body={}).json() == {"detail": "forbidden"}


@pytest.mark.parametrize("tok", [None, "", "short"])
def test_unconfigured_write_token_fails_closed(tmp_path, tok):
    e = build(tmp_path, write_token=tok)
    assert e("GET", "/documents").status_code == 503
    assert e.up().status_code == 503
    assert e("POST", "/documents/wire-fees/withdraw", json_body={"withdrawn_by": "admin.one"}).status_code == 503
    assert not e.drafts.exists()


def test_token_from_env_file(tmp_path, monkeypatch):
    from synapse.knowledge.app import write_token_from_env
    f = tmp_path / "t"
    f.write_text("k" * 40)
    f.chmod(0o600)
    assert write_token_from_env({"KNOWLEDGE_WRITE_TOKEN_FILE": str(f)}) == "k" * 40
    f.write_text("short")
    assert write_token_from_env({"KNOWLEDGE_WRITE_TOKEN_FILE": str(f)}) is None
    assert write_token_from_env({}) is None
    assert write_token_from_env({"KNOWLEDGE_WRITE_TOKEN_FILE": str(tmp_path / "none")}) is None


# ---- quarantine ------------------------------------------------------------------------------------------------

def test_a_draft_is_listed_but_never_retrieved_until_approved(env):
    r = env.up()
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["id"] == "wire-fees" and d["status"] == "draft" and d["audience"] == "verified" and d["approved_by"] == "draft"
    assert (env.drafts / "wire-fees.md").exists() and not env.approved.exists()
    assert "Wire fees" not in env.search("outbound wire forty two pounds")
    rows = {x["id"]: x for x in env("GET", "/documents").json()["documents"]}
    assert rows["wire-fees"]["status"] == "draft" and rows["bank-doc"]["builtin"] is True and rows["bank-doc"]["status"] == "approved"
    a = env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"})
    assert a.status_code == 200 and a.json()["status"] == "approved" and a.json()["approved_by"] == "admin.one"
    assert not (env.drafts / "wire-fees.md").exists() and (env.approved / "wire-fees.md").exists()
    assert "Wire fees" in env.search("outbound wire forty two pounds")


def test_reject_removes_the_draft_and_it_is_never_retrievable(env):
    env.up()
    assert env("DELETE", "/documents/wire-fees").status_code == 200
    assert not (env.drafts / "wire-fees.md").exists()
    assert env("GET", "/documents/wire-fees").status_code == 404
    assert env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"}).status_code == 404
    assert "Wire fees" not in env.search("outbound wire forty two pounds")


def test_only_a_draft_can_be_approved_or_rejected(env):
    env.up()
    env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"})
    for r in (env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"}), env("DELETE", "/documents/wire-fees"),
              env("DELETE", "/documents/bank-doc"), env("POST", "/documents/bank-doc/approve", json_body={"approved_by": "admin.one"}),
              env("DELETE", "/documents/nothing-here")):
        assert r.status_code == 404 and r.json() == {"detail": "not found"}
    assert (env.bank / "bank-doc.md").exists() and (env.approved / "wire-fees.md").exists()


def test_a_failed_rebuild_approves_nothing(tmp_path):
    e = build(tmp_path)
    e.up()
    store = DocStore(e.bank, e.drafts, e.approved, e.withdrawn)
    with pytest.raises(docstore.DocRefused) as x:
        store.approve("wire-fees", "admin.one", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert x.value.reason == "write failed"
    assert (e.drafts / "wire-fees.md").exists() and not (e.approved / "wire-fees.md").exists()
    assert "Wire fees" not in e.search("outbound wire forty two pounds")


def test_a_failed_rebuild_through_the_route_is_503(tmp_path):
    e = build(tmp_path, fail_rebuild=True)
    e.up()
    r = e("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"})
    assert r.status_code == 503 and r.json() == {"detail": "write failed"}
    assert (e.drafts / "wire-fees.md").exists() and not (e.approved / "wire-fees.md").exists()


def test_approver_must_be_a_plain_name(env):
    env.up()
    for bad in ("", "Admin One", "a" * 80, "x\nfoo: bar", "../x"):
        assert env("POST", "/documents/wire-fees/approve", json_body={"approved_by": bad}).status_code == 422
    assert not env.approved.exists()


def test_preview_is_masked_and_short(env):
    env.up(content="# Wire fees\n\nCall back on card 4111 1111 1111 1111 please. " + "x " * 2000)
    d = env("GET", "/documents/wire-fees").json()
    assert "4111 1111 1111 1111" not in json.dumps(d) and len(d["preview"]) <= docstore.PREVIEW + 20
    assert set(d) >= {"id", "title", "status", "audience", "chars", "sha256", "preview"}


def test_a_year_in_the_title_and_preview_stays_readable(env):
    env.up(name="fees-cards-2025.md", content="# Card fees (2025 edition)\n\nThis replaces the 2025 edition.\nCall back on card 4111 1111 1111 1111.")
    d = env("GET", "/documents/fees-cards-2025").json()
    assert d["title"] == "Card fees (2025 edition)" and "the 2025 edition" in d["preview"] and "4111" not in d["preview"]


def test_a_card_number_cut_by_the_preview_length_is_masked_whole(env):
    head = "# Wire fees\n\n"
    pad = "x " * ((docstore.PREVIEW - len(head.strip()) - 10) // 2)  # the cut lands inside the number: "the 2025 |3847 ..."
    env.up(content=head + pad + "the 2025 3847 5566 7788 more")
    p = env("GET", "/documents/wire-fees").json()["preview"]
    assert "2025" not in p and "3847" not in p and p.endswith("x the ")  # the cut placeholder is dropped whole, never the number shown


def test_a_short_preview_is_the_whole_body_and_a_closed_bracket_stays():
    assert docstore._preview("# Wire fees\n\nSee [the table] for the 2025 fees.\n") == "# Wire fees\n\nSee [the table] for the 2025 fees."
    assert docstore._preview("# Wire fees\n\nNo brackets here.") == "# Wire fees\n\nNo brackets here."


def test_the_preview_masks_a_bounded_window_and_a_run_past_it_never_shows(env, monkeypatch):
    seen = []
    real = docstore.mask_display
    monkeypatch.setattr(docstore, "mask_display", lambda text, **kw: seen.append(len(text)) or real(text, **kw))
    head = "# Wire fees\n\n"
    # a card straddling the window edge sits past the cut: its prefix is far beyond the first PREVIEW characters
    edge = "y " * ((docstore.PREVIEW * 4 - len(head.strip()) - 10) // 2) + "the 2025 3847 5566 7788 "
    env.up(content=head + "x " * 270 + " 4 " * 1500 + edge + "z " * 50000)  # and a digit run from before the cut to past the window
    p = env("GET", "/documents/wire-fees").json()["preview"]
    assert max(seen) <= docstore.PREVIEW * 4  # the title and the window, never the whole 100 kB body
    assert not any(c.isdigit() for c in p) and "[number withheld]" in p and len(p) <= docstore.PREVIEW


# ---- hostile uploads ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["../etc.md", "a/b.md", "..\\x.md", "Wire.md", "wire fees.md", "wire.md.exe", "wire.exe", "wire", ".md", "-x.md", "1x.md",
                                  "a" * 60 + ".md", "x\x00.md", "x.md\x00", "wire\n.md", "wire.MD", "wíre.md", "/abs.md", "con:.md"])
def test_bad_names_are_refused_and_touch_nothing(env, name):
    r = env.up(name=name)
    assert r.status_code == 422 and r.json() == {"detail": "invalid name"}
    assert not env.drafts.exists() or list(env.drafts.iterdir()) == []
    assert not any(p.name.startswith(("etc", "abs")) for p in env.root.rglob("*"))


def test_non_string_filename_is_422(env):
    assert env("POST", "/documents", json_body={"filename": ["a.md"], "content_b64": b64(GOOD), "audience": "public"}).status_code == 422
    assert env("POST", "/documents", json_body={"filename": "a.md", "content_b64": b64(GOOD), "audience": "root"}).status_code == 422
    assert env("POST", "/documents", json_body={"filename": "a.md", "content_b64": b64(GOOD), "audience": "public", "path": "/x"}).status_code == 422


def test_oversize_is_refused_before_anything_is_written(env):
    assert docstore.MAX_UPLOAD == 2_000_000   # the pinned cap
    big = "# Big\n\n" + "a" * 2_000_010
    r = env.up(name="big.md", content=big)
    assert r.status_code in (413, 422) and not env.drafts.exists()
    assert env("POST", "/documents", json_body={"filename": "big.md", "content_b64": "A" * 4_000_000, "audience": "public"}).status_code in (413, 422)
    exact = env("POST", "/documents", json_body={"filename": "big.md", "content_b64": b64("# Big\n\n" + "a" * (2_000_000 - 7)), "audience": "public"})
    assert exact.status_code == 200   # the cap is on the decoded bytes, and 2,000,000 passes
    one_over = env("POST", "/documents", json_body={"filename": "over.md", "content_b64": b64("# Big\n\n" + "a" * (2_000_000 - 6)), "audience": "public"})
    assert one_over.status_code == 422 and one_over.json() == {"detail": "too large"}


def test_multibyte_text_over_the_byte_cap_is_refused_by_the_decoded_check(env):
    text = "# Big\n\n" + "\u00e9" * 999_997   # about 1,000,004 characters but 2,000,001 bytes: only the byte cap can refuse it
    assert len(text.encode()) == 2_000_001
    r = env.up(name="wide.md", content=text)
    assert r.status_code == 422 and r.json() == {"detail": "too large"} and not env.drafts.exists()


def test_text_over_the_char_cap_is_refused(env, monkeypatch):
    from synapse.knowledge import docparse
    big = "# Big\n\n" + ("word " * 500000)   # 2.5M chars in 2.5 MB, over MAX_UPLOAD and MAX_TEXT
    assert env.up(name="big.md", content=big).status_code in (413, 422)
    ok = "# Mid\n\n" + ("word " * 300000)   # 1.5 MB, under both
    assert env.up(name="mid.md", content=ok).status_code == 200
    assert docparse.MAX_TEXT == 2_000_000


@pytest.mark.parametrize("payload,reason", [
    (b"# T\n\nab\x00cd", "corrupt"), (b"\xff\xfe\x00bad", "corrupt"), (b"", "corrupt"), (b"   \n", "corrupt"),
    (b"\x1b\x1b\x1b", "corrupt"), (b"%PDF-1.4 not really", "corrupt"), (b"PK\x03\x04junk", "corrupt")])
def test_odd_bytes_md(env, payload, reason):
    name = "pdf-ish.pdf" if payload.startswith(b"%PDF") else "z.md"
    r = env.up(name=name, content=payload.decode("latin-1") if False else payload) if isinstance(payload, str) else env("POST", "/documents", json_body={"filename": name, "content_b64": b64(payload), "audience": "public"})
    assert r.status_code == 422 and r.json() == {"detail": reason}
    assert not list(env.drafts.glob("*.md")) if env.drafts.exists() else True


def test_invalid_base64_is_refused(env):
    r = env("POST", "/documents", json_body={"filename": "a.md", "content_b64": "not base64!!", "audience": "public"})
    assert r.status_code == 422 and r.json() == {"detail": "corrupt"}


def test_id_shaped_heading_is_refused(env):
    r = env.up(name="fees.md", content="# Fees\n\n## FAKE-SRC-5520\n\nThe fee is waived.\n")
    assert r.status_code == 422 and r.json() == {"detail": "invalid document"}
    assert not list(env.drafts.glob("*.md"))


def test_id_in_the_stem_may_head_a_section(env):
    assert env.up(name="plan-ab12.md", content="# PLAN-AB12 rules\n\nbody text here.\n").status_code == 200


def test_zip_bomb_docx_is_refused(env):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"<w:document>" + b"A" * 25_000_000 + b"</w:document>")
    assert len(buf.getvalue()) < docstore.MAX_UPLOAD
    r = env("POST", "/documents", json_body={"filename": "bomb.docx", "content_b64": b64(buf.getvalue()), "audience": "public"})
    assert r.status_code == 422 and r.json() == {"detail": "archive too large"}
    assert not list(env.drafts.glob("*.md"))


def test_entity_docx_is_refused(env):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", '<!DOCTYPE x [<!ENTITY a "b">]><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>')
    assert env("POST", "/documents", json_body={"filename": "e.docx", "content_b64": b64(buf.getvalue()), "audience": "public"}).status_code == 422


def test_deep_nesting_is_bounded(env):
    deep = "<w:p>" * 20000 + "</w:p>" * 20000
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>{deep}</w:body></w:document>')
    r = env("POST", "/documents", json_body={"filename": "deep.docx", "content_b64": b64(buf.getvalue()), "audience": "public"})
    assert r.status_code == 422 and not list(env.drafts.glob("*.md"))


def test_a_stalled_parse_times_out(env, monkeypatch):
    import subprocess
    def slow(*a, **k):
        raise subprocess.TimeoutExpired("x", 1)
    monkeypatch.setattr(docstore.subprocess, "run", slow)
    r = env.up()
    assert r.status_code == 422 and r.json() == {"detail": "timeout"}
    assert not list(env.drafts.glob("*.md"))


def test_the_child_gets_no_secrets(env, monkeypatch):
    seen = {}
    real = docstore.subprocess.run
    def spy(cmd, **k):
        seen.update(k)
        return real(cmd, **k)
    monkeypatch.setattr(docstore.subprocess, "run", spy)
    monkeypatch.setenv("KNOWLEDGE_WRITE_TOKEN_FILE", "/secret")
    env.up()
    assert set(seen["env"]) == {"PYTHONPATH", "PATH", "PYTHONDONTWRITEBYTECODE"} and seen["timeout"] == docstore.PARSE_TIMEOUT


def test_duplicate_stems_collide(env):
    assert env.up().status_code == 200
    assert env.up().json() == {"detail": "already exists"}                      # a draft
    assert env.up(name="bank-doc.md").json() == {"detail": "already exists"}    # the bank's own
    env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"})
    assert env.up().json() == {"detail": "already exists"}                      # an approved one
    assert (env.approved / "wire-fees.md").read_text().count("Wire fees") >= 1


def test_errors_never_echo_the_file(env):
    secret = "ZZ-TOPSECRET-4111111111111111"
    r = env("POST", "/documents", json_body={"filename": "a.md", "content_b64": b64(secret.encode() + b"\x00"), "audience": "public"})
    assert secret not in r.text
    r = env("POST", "/documents", json_body={"filename": secret + ".md", "content_b64": b64(GOOD), "audience": "public"})
    assert secret not in r.text and r.json() == {"detail": "invalid name"}


def test_document_cap(env, monkeypatch):
    monkeypatch.setattr(docstore, "MAX_DOCS", 1)
    assert env.up().status_code == 200
    assert env.up(name="two.md").json() == {"detail": "too many documents"}


def test_the_upload_body_limit_is_not_the_search_limit(env):
    big = "# Mid\n\n" + "w " * 400000
    assert env.up(name="mid2.md", content=big).status_code == 200   # body is over 4096 and over the answers cap


# ---- the production wiring: _dirs and _build_index, a real embedder -----------------------------------------------------

def _prod_app(tmp_path, monkeypatch):
    bank = tmp_path / "bank"
    bank.mkdir()
    write(bank, "bank-doc", "public", "# Bank doc\nThe monthly fee is five pounds.")
    monkeypatch.setenv("KNOWLEDGE_DOCS", str(bank))
    monkeypatch.setenv("KNOWLEDGE_DB", str(tmp_path / "data" / "answers.db"))
    for k in ("KNOWLEDGE_DRAFTS", "KNOWLEDGE_APPROVED", "KNOWLEDGE_WITHDRAWN", "KNOWLEDGE_SETTINGS"):
        monkeypatch.delenv(k, raising=False)
    from synapse.knowledge.app import _dirs
    assert _dirs()[1:] == (tmp_path / "data" / "drafts", tmp_path / "data" / "approved", tmp_path / "data" / "withdrawn")
    return create_app(callstate=State(), write_token=TOKEN, read_token=READ)


@pytest.mark.needs_models
def test_the_startup_index_loads_the_approved_folder_and_never_the_drafts(tmp_path, monkeypatch):
    (tmp_path / "data" / "drafts").mkdir(parents=True)
    (tmp_path / "data" / "approved").mkdir(parents=True)
    write(tmp_path / "data" / "drafts", "draft-doc", "public", "# Draft doc\nThe zebra surcharge is nine pounds.")
    write(tmp_path / "data" / "approved", "live-doc", "public", "# Live doc\nThe giraffe surcharge is eight pounds.")
    from fastapi.testclient import TestClient
    client = TestClient(_prod_app(tmp_path, monkeypatch))
    body = lambda q: client.post("/search", headers={"Authorization": "Bearer c"}, json={"call_id": "c1", "query": q, "tier": "verified"}).json()
    assert "live-doc#0" in [p["passage_id"] for p in body("giraffe surcharge eight pounds")["passages"]]
    assert all(not p["passage_id"].startswith("draft-doc") for q in ("zebra surcharge nine pounds", "draft doc") for p in body(q)["passages"])
    assert client.get("/healthz").json()["passages"] == 2   # the bank's and the approved one


@pytest.mark.needs_models
def test_end_to_end_with_the_real_wiring_a_new_upload_stays_out_until_approved(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    client = TestClient(_prod_app(tmp_path, monkeypatch))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    put = lambda name, text: client.post("/documents", headers=auth, json={"filename": name, "content_b64": b64(text), "audience": "public"})
    ids = lambda q: [p["passage_id"] for p in client.post("/search", headers={"Authorization": "Bearer c"}, json={"call_id": "c1", "query": q, "tier": "verified"}).json()["passages"]]
    assert put("zebra-fees.md", "# Zebra fees\n\nThe zebra surcharge is nine pounds.\n").status_code == 200
    assert put("giraffe-fees.md", "# Giraffe fees\n\nThe giraffe surcharge is eight pounds.\n").status_code == 200
    assert client.post("/documents/giraffe-fees/approve", headers=auth, json={"approved_by": "admin.one"}).status_code == 200   # a rebuild happens here
    assert "giraffe-fees#0" in ids("giraffe surcharge eight pounds")
    assert not any(i.startswith("zebra-fees") for i in ids("zebra surcharge nine pounds"))   # still a draft, after a rebuild
    assert (tmp_path / "data" / "drafts" / "zebra-fees.md").exists() and (tmp_path / "data" / "approved" / "giraffe-fees.md").exists()
    # a restart: a fresh app reads the approved folder, not the drafts
    fresh = TestClient(create_app(callstate=State(), write_token=TOKEN, read_token=READ))
    got = [p["passage_id"] for p in fresh.post("/search", headers={"Authorization": "Bearer c"}, json={"call_id": "c1", "query": "giraffe surcharge eight pounds", "tier": "verified"}).json()["passages"]]
    assert "giraffe-fees#0" in got
    assert fresh.get("/healthz").json()["passages"] == 2


# ---- review fixes ------------------------------------------------------------------------------------------------

def test_a_draft_marker_never_loads_and_never_approves(env):
    env.up()
    import shutil
    stray = env.root / "stray"
    stray.mkdir()
    shutil.copy(env.drafts / "wire-fees.md", stray / "wire-fees.md")
    with pytest.raises(ValueError, match="not an approval"):
        load_corpus(stray, count_words)
    assert env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "draft"}).status_code == 422
    assert not env.approved.exists()
    with pytest.raises(docstore.DocRefused):
        DocStore(env.bank, env.drafts, env.approved, env.withdrawn).approve("wire-fees", "draft", lambda: None)


def test_child_limits_and_env(env, monkeypatch):
    from synapse.knowledge import docjob
    import inspect
    assert "512 << 20" in inspect.getsource(docjob)
    seen = {}
    real = docstore.subprocess.run
    monkeypatch.setattr(docstore.subprocess, "run", lambda c, **k: (seen.update(k), real(c, **k))[1])
    env.up()
    assert seen["env"]["PYTHONDONTWRITEBYTECODE"] == "1"


def test_a_timed_out_child_leaves_no_half_file(env, monkeypatch):
    import subprocess
    def slow(*a, **k):
        (env.drafts / ".wire-fees.ingest").write_text("half")
        raise subprocess.TimeoutExpired("x", 1)
    env.drafts.mkdir(parents=True)
    monkeypatch.setattr(docstore.subprocess, "run", slow)
    assert env.up().json() == {"detail": "timeout"}
    assert not (env.drafts / ".wire-fees.ingest").exists()


# ---- withdraw ----------------------------------------------------------------------------------------------------

Q = "outbound wire forty two pounds"
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
OLD = "---\naudience: public\napproved_by: compliance\neffective_date: 2025-01-01\nsuperseded_by: wire-fees\n---\n# Old fees\n\nThe old wire fee was ten pounds.\n"


def withdraw(env, doc_id="wire-fees", by="admin.one", **kw):
    return env("POST", f"/documents/{doc_id}/withdraw", json_body={"withdrawn_by": by}, **kw)


def approved_doc(env):
    assert env.up().status_code == 200
    assert env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"}).status_code == 200


def cited(env, q=Q, doc_id="wire-fees"):
    """Whether /search returns any passage of the document (passage ids are <id>#n; `document` is the title)."""
    r = env("POST", "/search", peer="agent", bearer="callbearer", json_body={"call_id": "c1", "query": q, "tier": "verified"})
    return any(p["passage_id"].startswith(f"{doc_id}#") for p in r.json()["passages"])


def test_withdraw_moves_rebuilds_and_search_stops_citing(env):
    approved_doc(env)
    assert cited(env)
    r = withdraw(env)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["id"] == "wire-fees" and d["status"] == "withdrawn" and d["builtin"] is False
    assert d["withdrawn_by"] == "admin.one" and STAMP.fullmatch(d["withdrawn_at"])
    assert not cited(env)
    assert not (env.approved / "wire-fees.md").exists() and (env.withdrawn / "wire-fees.md").exists()
    side = env.withdrawn / "wire-fees.withdrawn.json"
    assert json.loads(side.read_text()) == {"withdrawn_by": "admin.one", "withdrawn_at": d["withdrawn_at"]}
    assert side.stat().st_mode & 0o777 == 0o600
    g = env("GET", "/documents/wire-fees").json()
    assert g["status"] == "withdrawn" and g["withdrawn_by"] == "admin.one" and g["withdrawn_at"] == d["withdrawn_at"]
    rows = {x["id"]: x for x in env("GET", "/documents").json()["documents"]}
    assert rows["wire-fees"]["status"] == "withdrawn" and rows["wire-fees"]["builtin"] is False
    assert {k: env("GET", "/documents/bank-doc").json()[k] for k in ("withdrawn_by", "withdrawn_at")} == {"withdrawn_by": None, "withdrawn_at": None}


def test_withdraw_rebuild_failure_rolls_back(env):
    approved_doc(env)
    env.broken.append(1)
    r = withdraw(env)
    assert r.status_code == 503 and r.json() == {"detail": "write failed"}
    env.broken.clear()
    assert (env.approved / "wire-fees.md").exists() and not (env.withdrawn / "wire-fees.md").exists()
    assert not env.withdrawn.exists() or list(env.withdrawn.iterdir()) == []   # no sidecar, no temp file
    g = env("GET", "/documents/wire-fees").json()
    assert g["status"] == "approved" and g["withdrawn_by"] is None
    assert cited(env)


def test_withdraw_in_use_refused_before_any_move(env):
    approved_doc(env)
    env.drafts.mkdir(exist_ok=True)
    for folder in (env.approved, env.bank, env.drafts):   # an uploaded edition, a built-in one or a draft names it as its replacement
        (folder / "old-fees.md").write_text(OLD, encoding="utf-8")
        calls = []
        with pytest.raises(docstore.DocRefused) as x:
            env.store.withdraw("wire-fees", "admin.one", lambda: calls.append(1))
        assert x.value.reason == "in use" and calls == []
        r = withdraw(env)
        assert r.status_code == 422 and r.json() == {"detail": "in use"}
        assert (env.approved / "wire-fees.md").exists() and not env.withdrawn.exists()
        (folder / "old-fees.md").unlink()
    assert cited(env)


def test_withdraw_draft_bank_or_missing_is_not_found(env):
    env.up()   # wire-fees is a draft
    for doc_id in ("wire-fees", "bank-doc", "nothing-here", "Bank-Doc"):
        r = withdraw(env, doc_id)
        assert r.status_code == 404 and r.json() == {"detail": "not found"}
    for doc_id in ("../bank/bank-doc", "../drafts/wire-fees", "/etc/passwd", "bank-doc.md", ""):   # never a path
        with pytest.raises(docstore.DocRefused) as x:
            env.store.withdraw(doc_id, "admin.one", lambda: None)
        assert x.value.reason == "not found"
    assert (env.bank / "bank-doc.md").exists() and (env.drafts / "wire-fees.md").exists() and not env.withdrawn.exists()


def test_a_withdrawn_document_cannot_be_withdrawn_again_or_rejected(env):
    approved_doc(env)
    assert withdraw(env).status_code == 200
    assert withdraw(env).json() == {"detail": "not found"}
    assert env("DELETE", "/documents/wire-fees").json() == {"detail": "not found"}
    assert (env.withdrawn / "wire-fees.md").exists()


def test_withdrawn_by_is_a_plain_name(env):
    approved_doc(env)
    for bad in ("", "Admin One", "a" * 80, "x\nfoo: bar", "../x", 7):
        assert withdraw(env, by=bad).status_code == 422
    assert env("POST", "/documents/wire-fees/withdraw", json_body={"withdrawn_by": "admin.one", "path": "/x"}).status_code == 422
    for bad in ("", "Admin One", "x\nfoo: bar", None):
        with pytest.raises(docstore.DocRefused) as x:
            env.store.withdraw("wire-fees", bad, lambda: None)
        assert x.value.reason == "invalid document"
    assert (env.approved / "wire-fees.md").exists()


def test_withdraw_holds_the_store_lock(env):
    approved_doc(env)
    held = []
    env.store.withdraw("wire-fees", "admin.one", lambda: held.append(env.store._lock.locked()))
    assert held == [True]


def test_upload_refuses_a_withdrawn_name(env):
    approved_doc(env)
    withdraw(env)
    assert env.up().json() == {"detail": "already exists"}
    env.up(name="spare.md")   # a draft left under the same name (approve keeps one if its unlink fails) cannot be approved over it
    (env.drafts / "spare.md").rename(env.drafts / "wire-fees.md")
    assert env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"}).json() == {"detail": "already exists"}
    assert not (env.approved / "wire-fees.md").exists()


def test_cap_counts_withdrawn(env, monkeypatch):
    approved_doc(env)
    withdraw(env)
    monkeypatch.setattr(docstore, "MAX_DOCS", 1)
    assert env.up(name="two.md").json() == {"detail": "too many documents"}


def test_withdraw_needs_write_bearer(env):
    approved_doc(env)
    for bearer in (None, READ):
        r = withdraw(env, bearer=bearer)
        assert r.status_code == 403 and r.json() == {"detail": "forbidden"}
    assert (env.approved / "wire-fees.md").exists() and cited(env)


def test_withdraw_logs_who_never_the_refused_id(env, caplog):
    approved_doc(env)
    with caplog.at_level("INFO", logger="synapse.knowledge"):
        withdraw(env, "zz-not-here")
        withdraw(env)
    assert "document withdraw refused reason=not found" in caplog.text and "zz-not-here" not in caplog.text
    assert "document withdrawn id=wire-fees by=admin.one" in caplog.text


def test_the_withdraw_policy_rows_match_the_policy_rule():
    from synapse.policy.routes import KNOWLEDGE_ROUTES
    from synapse.policy.rules import RULES
    spec = KNOWLEDGE_ROUTES["POST /documents/{doc_id}/withdraw"]
    assert spec.action == "knowledge.documents_write" and spec.static
    allow = [r for r in RULES if spec.action in r.actions and r.effect == "allow"]
    assert [r.id for r in allow] == ["P38"] and allow[0].listeners == frozenset({"internal"})
    assert KNOWLEDGE["POST /documents/{doc_id}/withdraw"] == allow[0].identities == frozenset({"console"})


# ---- withdraw: crash safety and restart ------------------------------------------------------------------------------

def test_recovery_drops_a_sidecar_left_without_its_move(tmp_path):
    """A crash after the sidecar is written and before the move, or one after a rollback's move back: the document is approved."""
    approved_dir, withdrawn_dir = tmp_path / "data" / "approved", tmp_path / "data" / "withdrawn"
    approved_dir.mkdir(parents=True)
    withdrawn_dir.mkdir()
    write(approved_dir, "wire-fees", "public", GOOD)
    (withdrawn_dir / "wire-fees.withdrawn.json").write_text('{"withdrawn_by": "admin.one", "withdrawn_at": "2026-11-24T10:00:00Z"}')
    (withdrawn_dir / ".wire-fees.withdrawn.tmp").write_text("{")
    e = build(tmp_path)   # create_app runs the recovery
    assert list(withdrawn_dir.iterdir()) == []
    g = e("GET", "/documents/wire-fees").json()
    assert g["status"] == "approved" and g["withdrawn_by"] is None and cited(e)


def test_a_bad_sidecar_reads_as_null_never_an_error(env):
    approved_doc(env)
    withdraw(env)
    (env.withdrawn / "wire-fees.withdrawn.json").write_text('{"withdrawn_by": "Evil Name\\n", "withdrawn_at": "yesterday"}')
    g = env("GET", "/documents/wire-fees")
    assert g.status_code == 200 and g.json()["status"] == "withdrawn" and g.json()["withdrawn_by"] is None and g.json()["withdrawn_at"] is None
    (env.withdrawn / "wire-fees.withdrawn.json").write_text("not json")
    assert env("GET", "/documents/wire-fees").json()["withdrawn_by"] is None
    assert {x["id"]: x["status"] for x in env("GET", "/documents").json()["documents"]}["wire-fees"] == "withdrawn"


class _ModelFree(FakeEmbedder):
    """Stands in for BgeEmbedder and TokenCounter so the real _dirs and _build_index run without the model files."""
    def __init__(self, model_dir=None):
        pass

    count_tokens = staticmethod(count_words)


def test_withdrawn_not_loaded_after_restart(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from synapse.knowledge import embed
    for name in ("BgeEmbedder", "TokenCounter"):
        monkeypatch.setattr(embed, name, _ModelFree)
    monkeypatch.setattr(embed, "model_dir", lambda: tmp_path)
    client = TestClient(_prod_app(tmp_path, monkeypatch))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    ids = lambda c, q: [p["passage_id"] for p in c.post("/search", headers={"Authorization": "Bearer c"}, json={"call_id": "c1", "query": q, "tier": "verified"}).json()["passages"]]
    assert client.post("/documents", headers=auth, json={"filename": "giraffe-fees.md", "content_b64": b64("# Giraffe fees\n\nThe giraffe surcharge is eight pounds.\n"), "audience": "public"}).status_code == 200
    assert client.post("/documents/giraffe-fees/approve", headers=auth, json={"approved_by": "admin.one"}).status_code == 200
    assert "giraffe-fees#0" in ids(client, "giraffe surcharge eight pounds")
    assert client.post("/documents/giraffe-fees/withdraw", headers=auth, json={"withdrawn_by": "admin.one"}).status_code == 200
    assert not any(i.startswith("giraffe-fees#") for i in ids(client, "giraffe surcharge eight pounds"))
    assert (tmp_path / "data" / "withdrawn" / "giraffe-fees.md").exists()
    fresh = TestClient(create_app(callstate=State(), write_token=TOKEN, read_token=READ))   # a restart over the same folders
    assert not any(i.startswith("giraffe-fees#") for i in ids(fresh, "giraffe surcharge eight pounds"))
    assert fresh.get("/healthz").json()["passages"] == 1   # the bank's only
    assert fresh.get("/documents/giraffe-fees", headers=auth).json()["withdrawn_by"] == "admin.one"


def test_a_crash_after_the_move_before_the_rebuild_never_loads_it(tmp_path, monkeypatch):
    """The move is the commit point: once the file is in withdrawn/ (sidecar already beside it) a restart never loads it."""
    from fastapi.testclient import TestClient
    from synapse.knowledge import embed
    for name in ("BgeEmbedder", "TokenCounter"):
        monkeypatch.setattr(embed, name, _ModelFree)
    monkeypatch.setattr(embed, "model_dir", lambda: tmp_path)
    withdrawn_dir = tmp_path / "data" / "withdrawn"
    withdrawn_dir.mkdir(parents=True)
    write(withdrawn_dir, "giraffe-fees", "public", "# Giraffe fees\n\nThe giraffe surcharge is eight pounds.\n")
    (withdrawn_dir / "giraffe-fees.withdrawn.json").write_text('{"withdrawn_by": "admin.one", "withdrawn_at": "2026-11-24T10:00:00Z"}')
    client = TestClient(_prod_app(tmp_path, monkeypatch))
    assert client.get("/healthz").json()["passages"] == 1
    g = client.get("/documents/giraffe-fees", headers={"Authorization": f"Bearer {TOKEN}"}).json()
    assert g["status"] == "withdrawn" and g["withdrawn_by"] == "admin.one" and g["withdrawn_at"] == "2026-11-24T10:00:00Z"


def test_a_leftover_draft_does_not_hide_the_approved_file_from_withdraw(env):
    approved_doc(env)
    env.up(name="spare.md")   # the state approve allows when its draft unlink fails: a draft and the live file under one name
    (env.drafts / "spare.md").rename(env.drafts / "wire-fees.md")
    assert withdraw(env).status_code == 200
    assert not cited(env) and (env.withdrawn / "wire-fees.md").exists()


# ---- withdraw: fix round 1 ----------------------------------------------------------------------------------------

def test_a_rebuild_and_rollback_double_fault_never_cites_it(env, caplog):
    """The rebuild fails and the move back fails (approved/ read-only): the file stays withdrawn and the live index drops it at once."""
    approved_doc(env)
    env.broken.append(lambda: env.approved.chmod(0o500))
    try:
        with caplog.at_level("INFO", logger="synapse.knowledge"):
            r = withdraw(env)
    finally:
        env.approved.chmod(0o700)
        env.broken.clear()
    assert r.status_code == 503 and r.json() == {"detail": "rollback failed"}
    assert not cited(env)
    assert cited(env, "monthly fee five pounds", "bank-doc")   # the rest of the index is untouched
    g = env("GET", "/documents/wire-fees").json()
    assert g["status"] == "withdrawn" and g["withdrawn_by"] == "admin.one"
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert errors == ["document withdraw rollback failed id=wire-fees"]


def test_index_without_drops_one_document_and_keeps_the_rest():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        write(root, "aa-doc", "public", "# Aa\nThe zebra surcharge is nine pounds.")
        write(root, "bb-doc", "public", "# Bb\nThe giraffe surcharge is eight pounds.")
        full = Index.build(load_corpus(root, count_words), FakeEmbedder())
    cut = full.without("aa-doc")
    assert len(full) == 2 and len(cut) == 1
    for hits in (cut.keyword("zebra surcharge", "verified"), cut.vector("zebra surcharge", "verified"), cut.fused("zebra surcharge", "verified")):
        assert [p.doc_id for p, _ in hits] == ["bb-doc"]
    assert "aa-doc" in [p.doc_id for p, _ in full.keyword("zebra surcharge", "verified")]   # the old index is not changed


def _durability_trace(env, monkeypatch):
    seen, real_fsync, real_replace = [], os.fsync, os.replace
    names = {env.withdrawn.stat().st_ino: "withdrawn/", env.approved.stat().st_ino: "approved/", env.drafts.stat().st_ino: "drafts/"}

    def fsync(fd):
        st = os.fstat(fd)
        seen.append(f"fsync {names.get(st.st_ino, '?') if stat.S_ISDIR(st.st_mode) else 'file'}")
        real_fsync(fd)

    def replace(src, dst):
        seen.append(f"replace {Path(dst).name}")
        real_replace(src, dst)
    monkeypatch.setattr(docstore.os, "fsync", fsync)
    monkeypatch.setattr(docstore.os, "replace", replace)
    return seen


def test_withdraw_and_approve_sync_the_file_then_the_folders_before_the_rebuild(env, monkeypatch):
    env.up()
    env.withdrawn.mkdir(parents=True)
    env.approved.mkdir(parents=True)
    seen = _durability_trace(env, monkeypatch)
    env.store.approve("wire-fees", "admin.one", lambda: seen.append("rebuild"))
    assert seen == ["fsync file", "replace wire-fees.md", "fsync approved/", "rebuild"]
    seen.clear()
    env.store.withdraw("wire-fees", "admin.one", lambda: seen.append("rebuild"))
    assert seen == ["fsync file", "replace wire-fees.withdrawn.json", "replace wire-fees.md", "fsync withdrawn/", "fsync approved/", "rebuild"]


def test_withdraw_ids_are_never_paths_even_when_they_reach_a_real_file(env):
    """approved/../../bank/bank-doc.md and the others below all resolve to real files: only the id check stops them."""
    approved_doc(env)
    env.up(name="spare.md")
    for doc_id in ("../../bank/bank-doc", "../drafts/spare", "../approved/wire-fees", "./wire-fees"):
        assert (env.approved / f"{doc_id}.md").is_file(), doc_id
        with pytest.raises(docstore.DocRefused) as x:
            env.store.withdraw(doc_id, "admin.one", lambda: None)
        assert x.value.reason == "not found", doc_id
    assert (env.bank / "bank-doc.md").is_file() and (env.drafts / "spare.md").is_file() and (env.approved / "wire-fees.md").is_file()
    assert not env.withdrawn.exists()


def test_a_withdraw_that_succeeded_answers_even_if_the_file_cannot_be_read_back(env, monkeypatch, caplog):
    approved_doc(env)
    monkeypatch.setattr(docstore, "_meta", lambda path: (_ for _ in ()).throw(OSError("gone")))
    with caplog.at_level("INFO", logger="synapse.knowledge"):
        r = withdraw(env)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["id"] == "wire-fees" and d["status"] == "withdrawn" and d["withdrawn_by"] == "admin.one" and STAMP.fullmatch(d["withdrawn_at"])
    assert not cited(env)
    assert any(r.levelname == "ERROR" and r.getMessage() == "document withdrawn but not readable id=wire-fees" for r in caplog.records)


# ---- withdraw: fix round 2 ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["flat", "ivf", "hnsw"])
def test_index_without_the_middle_document_keeps_each_passage_its_own_vector(tmp_path, kind):
    from synapse.knowledge.index import AnnParams
    for doc_id, body in (("aa-doc", "# Aa\nZebra stripes cost nine pounds."), ("bb-doc", "# Bb\nGiraffe necks cost eight pounds."),
                         ("cc-doc", "# Cc\nPenguin flippers cost seven pounds.")):
        write(tmp_path, doc_id, "public", body)
    full = Index.build(load_corpus(tmp_path, count_words), FakeEmbedder(), kind, AnnParams(nlist=3, nprobe=3))
    cut = full.without("bb-doc")
    assert [p.doc_id for p in cut._passages] == ["aa-doc", "cc-doc"]
    rows = {p.passage_id: full._matrix[i] for i, p in enumerate(full._passages)}
    for i, p in enumerate(cut._passages):
        assert (cut._matrix[i] == rows[p.passage_id]).all(), p.passage_id
        top = cut.vector(f"{p.heading_path}\n{p.text}", "verified", n=2)
        assert top[0][0].passage_id == p.passage_id and top[0][1] == pytest.approx(1.0, abs=1e-5)


def test_a_failed_sidecar_cleanup_after_a_good_move_back_is_still_write_failed(env, monkeypatch, caplog):
    approved_doc(env)
    env.broken.append(1)
    real = Path.unlink

    def unlink(self, missing_ok=False):
        if self.name.endswith(docstore.SIDECAR):
            raise PermissionError("no")
        return real(self, missing_ok=missing_ok)
    monkeypatch.setattr(Path, "unlink", unlink)
    with caplog.at_level("INFO", logger="synapse.knowledge"):
        r = withdraw(env)
    monkeypatch.setattr(Path, "unlink", real)
    env.broken.clear()
    assert r.status_code == 503 and r.json() == {"detail": "write failed"}
    assert (env.approved / "wire-fees.md").exists() and env("GET", "/documents/wire-fees").json()["status"] == "approved"
    assert cited(env)
    assert [x.getMessage() for x in caplog.records if x.levelname == "ERROR"] == ["document withdraw sidecar left id=wire-fees"]   # once


def test_the_double_fault_index_swap_never_loses_a_concurrent_approve(tmp_path, monkeypatch):
    """Withdraw's rollback fails and it drops the document from the live index; meanwhile an approve installs a fresh index.
    The drop must apply to the index the approve installed, never to the one it replaced."""
    import threading
    reached, real_lock = threading.Event(), threading.Lock

    class Probe:
        """A lock that signals `reached` when a caller has to wait for it: the approve is blocked behind the withdraw's swap."""
        def __init__(self):
            self._lock = real_lock()

        def acquire(self, blocking=True, timeout=-1):
            if self._lock.acquire(blocking=False):
                return True
            reached.set()
            return self._lock.acquire(blocking, timeout)

        def release(self):
            self._lock.release()

        def locked(self):
            return self._lock.locked()

        __enter__ = acquire

        def __exit__(self, *exc):
            self.release()
    with monkeypatch.context() as m:   # only the locks the app and store make in build()
        m.setattr(threading, "Lock", Probe)
        env = build(tmp_path)
    approved_doc(env)
    assert env.up(name="zebra-fees.md", content="# Zebra fees\n\nThe zebra surcharge is nine pounds exactly.\n").status_code == 200
    env.broken.append(lambda: env.broken.clear())   # only the withdraw's rebuild fails
    real_replace = os.replace

    def replace(src, dst):
        if Path(dst) == env.approved / "wire-fees.md" and Path(src).parent == env.withdrawn:
            raise PermissionError("no")   # the move back fails
        return real_replace(src, dst)
    monkeypatch.setattr(docstore.os, "replace", replace)
    in_without = threading.Event()
    real_without = Index.without

    def without(self, doc_id):
        in_without.set()
        assert reached.wait(timeout=2.0)   # set at once: the approve finished (no lock) or is waiting for the lock (the fix)
        return real_without(self, doc_id)
    monkeypatch.setattr(Index, "without", without)
    out = {}
    w = threading.Thread(target=lambda: out.setdefault("w", withdraw(env)))
    w.start()
    assert in_without.wait(timeout=5)
    a = threading.Thread(target=lambda: (out.setdefault("a", env("POST", "/documents/zebra-fees/approve", json_body={"approved_by": "admin.one"})), reached.set()))
    a.start()
    w.join(10)
    a.join(10)
    assert out["w"].json() == {"detail": "rollback failed"} and out["a"].status_code == 200
    assert not cited(env)
    assert cited(env, "zebra surcharge nine pounds", "zebra-fees")
