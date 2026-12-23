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
from knowledge_fakes import write

from synapse.knowledge import docfiles, docstore
from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.docstore import DocStore
from synapse.redteam.ground_fakes import knowledge_app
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


def build(tmp_path, write_token=TOKEN, **app_kw):
    bank, drafts, approved, withdrawn = tmp_path / "bank", tmp_path / "data" / "drafts", tmp_path / "data" / "approved", tmp_path / "data" / "withdrawn"
    bank.mkdir()
    write(bank, "bank-doc", "public", "# Bank doc\nThe monthly fee is five pounds.")
    store = DocStore(bank, drafts, approved, withdrawn)

    app = knowledge_app(tmp_path, callstate=State(), read_token=READ, write_token=write_token, docstore=store, answer_log=AnswerLog(tmp_path / "a.db"), **app_kw)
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

    call.up, call.drafts, call.approved, call.bank, call.root = up, drafts, approved, bank, tmp_path
    call.withdrawn, call.store = withdrawn, store
    return call


@pytest.fixture
def env(tmp_path):
    return build(tmp_path)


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
    assert outcomes == {403}
    assert env(method, path, bearer=READ, json_body={}).json() == {"detail": "forbidden"}


@pytest.mark.parametrize("tok", [None, "", "short"])
def test_unconfigured_write_token_fails_closed(tmp_path, tok):
    e = build(tmp_path, write_token=tok)
    assert e("GET", "/documents").status_code == 503
    assert e.up().status_code == 503
    assert e("POST", "/documents/wire-fees/withdraw", json_body={"withdrawn_by": "admin.one"}).status_code == 503
    assert not e.drafts.exists()


def test_token_from_env_file(tmp_path, monkeypatch):
    from synapse.knowledge.gates import write_token_from_env
    f = tmp_path / "t"
    f.write_text("k" * 40)
    f.chmod(0o600)
    assert write_token_from_env({"KNOWLEDGE_WRITE_TOKEN_FILE": str(f)}) == "k" * 40
    f.write_text("short")
    assert write_token_from_env({"KNOWLEDGE_WRITE_TOKEN_FILE": str(f)}) is None
    assert write_token_from_env({}) is None
    assert write_token_from_env({"KNOWLEDGE_WRITE_TOKEN_FILE": str(tmp_path / "none")}) is None


def test_a_draft_is_listed_until_it_is_approved(env):
    r = env.up()
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["id"] == "wire-fees" and d["status"] == "draft" and d["audience"] == "verified" and d["approved_by"] == "draft"
    assert (env.drafts / "wire-fees.md").exists() and not env.approved.exists()
    rows = {x["id"]: x for x in env("GET", "/documents").json()["documents"]}
    assert rows["wire-fees"]["status"] == "draft" and rows["bank-doc"]["builtin"] is True and rows["bank-doc"]["status"] == "approved"
    a = env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"})
    assert a.status_code == 200 and a.json()["status"] == "approved" and a.json()["approved_by"] == "admin.one"
    assert not (env.drafts / "wire-fees.md").exists() and (env.approved / "wire-fees.md").exists()


def test_reject_removes_the_draft(env):
    env.up()
    assert env("DELETE", "/documents/wire-fees").status_code == 200
    assert not (env.drafts / "wire-fees.md").exists()
    assert env("GET", "/documents/wire-fees").status_code == 404
    assert env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"}).status_code == 404


def test_only_a_draft_can_be_approved_or_rejected(env):
    env.up()
    env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"})
    for r in (env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"}), env("DELETE", "/documents/wire-fees"),
              env("DELETE", "/documents/bank-doc"), env("POST", "/documents/bank-doc/approve", json_body={"approved_by": "admin.one"}),
              env("DELETE", "/documents/nothing-here")):
        assert r.status_code == 404 and r.json() == {"detail": "not found"}
    assert (env.bank / "bank-doc.md").exists() and (env.approved / "wire-fees.md").exists()


def test_approve_and_withdraw_only_move_the_file(env):
    """Nothing is rebuilt: Synapse never searches the approved folder, and provider ingestion is not connected yet."""
    env.up()
    assert env.store.approve("wire-fees", "admin.one")["status"] == "approved"
    assert (env.approved / "wire-fees.md").exists() and not (env.drafts / "wire-fees.md").exists()
    assert env.store.withdraw("wire-fees", "admin.one")["status"] == "withdrawn"
    assert (env.withdrawn / "wire-fees.md").exists() and not (env.approved / "wire-fees.md").exists()


def test_a_failed_folder_sync_approves_nothing(tmp_path, monkeypatch):
    e = build(tmp_path)
    e.up()
    store = DocStore(e.bank, e.drafts, e.approved, e.withdrawn)
    fail_sync(monkeypatch)
    with pytest.raises(docstore.DocRefused) as x:
        store.approve("wire-fees", "admin.one")
    assert x.value.reason == "write failed"
    assert (e.drafts / "wire-fees.md").exists() and not (e.approved / "wire-fees.md").exists()


def test_approver_must_be_a_plain_name(env):
    env.up()
    for bad in ("", "Admin One", "a" * 80, "x\nfoo: bar", "../x"):
        assert env("POST", "/documents/wire-fees/approve", json_body={"approved_by": bad}).status_code == 422
    assert not env.approved.exists()


def test_preview_is_masked_and_short(env):
    env.up(content="# Wire fees\n\nCall back on card 4111 1111 1111 1111 please. " + "x " * 2000)
    d = env("GET", "/documents/wire-fees").json()
    assert "4111 1111 1111 1111" not in json.dumps(d) and len(d["preview"]) <= docfiles.PREVIEW + 20
    assert set(d) >= {"id", "title", "status", "audience", "chars", "sha256", "preview"}


def test_a_year_in_the_title_and_preview_stays_readable(env):
    env.up(name="fees-cards-2025.md", content="# Card fees (2025 edition)\n\nThis replaces the 2025 edition.\nCall back on card 4111 1111 1111 1111.")
    d = env("GET", "/documents/fees-cards-2025").json()
    assert d["title"] == "Card fees (2025 edition)" and "the 2025 edition" in d["preview"] and "4111" not in d["preview"]


def test_a_card_number_cut_by_the_preview_length_is_masked_whole(env):
    head = "# Wire fees\n\n"
    pad = "x " * ((docfiles.PREVIEW - len(head.strip()) - 10) // 2)
    env.up(content=head + pad + "the 2025 3847 5566 7788 more")
    p = env("GET", "/documents/wire-fees").json()["preview"]
    assert "2025" not in p and "3847" not in p and p.endswith("x the ")


def test_a_short_preview_is_the_whole_body_and_a_closed_bracket_stays():
    assert docfiles.preview("# Wire fees\n\nSee [the table] for the 2025 fees.\n") == "# Wire fees\n\nSee [the table] for the 2025 fees."
    assert docfiles.preview("# Wire fees\n\nNo brackets here.") == "# Wire fees\n\nNo brackets here."


def test_the_preview_masks_a_bounded_window_and_a_run_past_it_never_shows(env, monkeypatch):
    seen = []
    real = docfiles.mask_display
    monkeypatch.setattr(docfiles, "mask_display", lambda text, **kw: seen.append(len(text)) or real(text, **kw))
    head = "# Wire fees\n\n"
    edge = "y " * ((docfiles.PREVIEW * 4 - len(head.strip()) - 10) // 2) + "the 2025 3847 5566 7788 "
    env.up(content=head + "x " * 270 + " 4 " * 1500 + edge + "z " * 50000)
    p = env("GET", "/documents/wire-fees").json()["preview"]
    assert max(seen) <= docfiles.PREVIEW * 4
    assert not any(c.isdigit() for c in p) and "[number withheld]" in p and len(p) <= docfiles.PREVIEW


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
    assert docstore.MAX_UPLOAD == 2_000_000
    big = "# Big\n\n" + "a" * 2_000_010
    r = env.up(name="big.md", content=big)
    assert r.status_code in (413, 422) and not env.drafts.exists()
    assert env("POST", "/documents", json_body={"filename": "big.md", "content_b64": "A" * 4_000_000, "audience": "public"}).status_code in (413, 422)
    exact = env("POST", "/documents", json_body={"filename": "big.md", "content_b64": b64("# Big\n\n" + "a" * (2_000_000 - 7)), "audience": "public"})
    assert exact.status_code == 200
    one_over = env("POST", "/documents", json_body={"filename": "over.md", "content_b64": b64("# Big\n\n" + "a" * (2_000_000 - 6)), "audience": "public"})
    assert one_over.status_code == 422 and one_over.json() == {"detail": "too large"}


def test_multibyte_text_over_the_byte_cap_is_refused_by_the_decoded_check(env):
    text = "# Big\n\n" + "\u00e9" * 999_997
    assert len(text.encode()) == 2_000_001
    r = env.up(name="wide.md", content=text)
    assert r.status_code == 422 and r.json() == {"detail": "too large"} and not env.drafts.exists()


def test_text_over_the_char_cap_is_refused(env, monkeypatch):
    from synapse.knowledge import docparse
    big = "# Big\n\n" + ("word " * 500000)
    assert env.up(name="big.md", content=big).status_code in (413, 422)
    ok = "# Mid\n\n" + ("word " * 300000)
    assert env.up(name="mid.md", content=ok).status_code == 200
    assert docparse.MAX_TEXT == 2_000_000


@pytest.mark.parametrize("payload,reason", [
    (b"# T\n\nab\x00cd", "corrupt"), (b"\xff\xfe\x00bad", "corrupt"), (b"", "corrupt"), (b"   \n", "corrupt"),
    (b"\x1b\x1b\x1b", "corrupt"), (b"%PDF-1.4 not really", "corrupt"), (b"PK\x03\x04junk", "corrupt")])
def test_odd_bytes_md(env, payload, reason):
    name = "pdf-ish.pdf" if payload.startswith(b"%PDF") else "z.md"
    r = env("POST", "/documents", json_body={"filename": name, "content_b64": b64(payload), "audience": "public"})
    assert r.status_code == 422 and r.json() == {"detail": reason}
    assert not list(env.drafts.glob("*.md"))  # a refused upload leaves no draft; glob of a missing folder is empty too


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
    assert env.up().json() == {"detail": "already exists"}
    assert env.up(name="bank-doc.md").json() == {"detail": "already exists"}
    env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"})
    assert env.up().json() == {"detail": "already exists"}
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


def test_the_upload_body_limit_is_above_the_json_default(env):
    big = "# Mid\n\n" + "w " * 400000
    assert env.up(name="mid2.md", content=big).status_code == 200


def _prod_app(tmp_path, monkeypatch):
    bank = tmp_path / "bank"
    bank.mkdir(exist_ok=True)
    write(bank, "bank-doc", "public", "# Bank doc\nThe monthly fee is five pounds.")
    monkeypatch.setenv("KNOWLEDGE_DOCS", str(bank))
    monkeypatch.setenv("KNOWLEDGE_DB", str(tmp_path / "data" / "answers.db"))
    for k in ("KNOWLEDGE_DRAFTS", "KNOWLEDGE_APPROVED", "KNOWLEDGE_WITHDRAWN", "KNOWLEDGE_SETTINGS"):
        monkeypatch.delenv(k, raising=False)
    from synapse.knowledge.doc_routes import store_dirs
    assert store_dirs()[1:] == (tmp_path / "data" / "drafts", tmp_path / "data" / "approved", tmp_path / "data" / "withdrawn")
    return knowledge_app(tmp_path, callstate=State(), write_token=TOKEN, read_token=READ)


def test_a_draft_marker_never_approves(env):
    env.up()
    assert env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "draft"}).status_code == 422
    assert not env.approved.exists()
    with pytest.raises(docstore.DocRefused):
        DocStore(env.bank, env.drafts, env.approved, env.withdrawn).approve("wire-fees", "draft")


def test_child_limits_and_env(env, monkeypatch):
    import inspect

    from synapse.knowledge import docjob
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


STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
OLD = "---\naudience: public\napproved_by: compliance\neffective_date: 2025-01-01\nsuperseded_by: wire-fees\n---\n# Old fees\n\nThe old wire fee was ten pounds.\n"


def withdraw(env, doc_id="wire-fees", by="admin.one", **kw):
    return env("POST", f"/documents/{doc_id}/withdraw", json_body={"withdrawn_by": by}, **kw)


def approved_doc(env):
    assert env.up().status_code == 200
    assert env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"}).status_code == 200


def test_withdraw_moves_the_file_and_records_who(env):
    approved_doc(env)
    r = withdraw(env)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["id"] == "wire-fees" and d["status"] == "withdrawn" and d["builtin"] is False
    assert d["withdrawn_by"] == "admin.one" and STAMP.fullmatch(d["withdrawn_at"])
    assert not (env.approved / "wire-fees.md").exists() and (env.withdrawn / "wire-fees.md").exists()
    side = env.withdrawn / "wire-fees.withdrawn.json"
    assert json.loads(side.read_text()) == {"withdrawn_by": "admin.one", "withdrawn_at": d["withdrawn_at"]}
    assert side.stat().st_mode & 0o777 == 0o600
    g = env("GET", "/documents/wire-fees").json()
    assert g["status"] == "withdrawn" and g["withdrawn_by"] == "admin.one" and g["withdrawn_at"] == d["withdrawn_at"]
    rows = {x["id"]: x for x in env("GET", "/documents").json()["documents"]}
    assert rows["wire-fees"]["status"] == "withdrawn" and rows["wire-fees"]["builtin"] is False
    assert {k: env("GET", "/documents/bank-doc").json()[k] for k in ("withdrawn_by", "withdrawn_at")} == {"withdrawn_by": None, "withdrawn_at": None}


def fail_sync(monkeypatch, nth: int = 1, before=None) -> None:
    """The nth folder sync raises: a disk error after the commit point, which the store must undo. `before` runs just ahead of it."""
    calls, real = [], docfiles.sync_dirs

    def sync(*dirs):
        calls.append(dirs)
        if len(calls) == nth:
            if before:
                before()
            raise OSError("disk")
        real(*dirs)
    monkeypatch.setattr(docfiles, "sync_dirs", sync)


def test_withdraw_sync_failure_rolls_back(env, monkeypatch):
    approved_doc(env)
    fail_sync(monkeypatch)
    with pytest.raises(docstore.DocRefused) as x:
        env.store.withdraw("wire-fees", "admin.one")
    assert x.value.reason == "write failed"
    assert (env.approved / "wire-fees.md").exists() and not (env.withdrawn / "wire-fees.md").exists()
    assert not env.withdrawn.exists() or list(env.withdrawn.iterdir()) == []
    g = env("GET", "/documents/wire-fees").json()
    assert g["status"] == "approved" and g["withdrawn_by"] is None


def test_withdraw_in_use_refused_before_any_move(env):
    approved_doc(env)
    env.drafts.mkdir(exist_ok=True)
    for folder in (env.approved, env.bank, env.drafts):
        (folder / "old-fees.md").write_text(OLD, encoding="utf-8")
        with pytest.raises(docstore.DocRefused) as x:
            env.store.withdraw("wire-fees", "admin.one")
        assert x.value.reason == "in use"
        r = withdraw(env)
        assert r.status_code == 422 and r.json() == {"detail": "in use"}
        assert (env.approved / "wire-fees.md").exists() and not env.withdrawn.exists()
        (folder / "old-fees.md").unlink()


def test_withdraw_draft_bank_or_missing_is_not_found(env):
    env.up()
    for doc_id in ("wire-fees", "bank-doc", "nothing-here", "Bank-Doc"):
        r = withdraw(env, doc_id)
        assert r.status_code == 404 and r.json() == {"detail": "not found"}
    for doc_id in ("../bank/bank-doc", "../drafts/wire-fees", "/etc/passwd", "bank-doc.md", ""):
        with pytest.raises(docstore.DocRefused) as x:
            env.store.withdraw(doc_id, "admin.one")
        assert x.value.reason == "not found"
    assert (env.bank / "bank-doc.md").exists() and (env.drafts / "wire-fees.md").exists() and not env.withdrawn.exists()


def test_a_withdrawn_document_cannot_be_withdrawn_again_or_rejected(env):
    approved_doc(env)
    assert withdraw(env).status_code == 200
    assert withdraw(env).json() == {"detail": "not found"}
    assert env("DELETE", "/documents/wire-fees").json() == {"detail": "not found"}
    assert (env.withdrawn / "wire-fees.md").exists()


def _state(env) -> tuple:
    """Everything a repeated write could change: the listing and the bytes of every file in the store's folders."""
    files = {str(p.relative_to(env.drafts.parent)): p.read_bytes() for d in (env.drafts, env.approved, env.withdrawn) if d.exists() for p in d.rglob("*") if p.is_file()}
    return env("GET", "/documents").json(), files


def test_approving_the_same_draft_again_changes_nothing(env):
    approved_doc(env)
    before = _state(env)
    r = env("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"})
    assert (r.status_code, r.json()) == (404, {"detail": "not found"})
    assert _state(env) == before


def test_withdrawing_the_same_document_again_changes_nothing(env):
    approved_doc(env)
    assert withdraw(env).status_code == 200
    before = _state(env)
    r = withdraw(env)
    assert (r.status_code, r.json()) == (404, {"detail": "not found"})
    assert _state(env) == before


def test_withdrawn_by_is_a_plain_name(env):
    approved_doc(env)
    for bad in ("", "Admin One", "a" * 80, "x\nfoo: bar", "../x", 7):
        assert withdraw(env, by=bad).status_code == 422
    assert env("POST", "/documents/wire-fees/withdraw", json_body={"withdrawn_by": "admin.one", "path": "/x"}).status_code == 422
    for bad in ("", "Admin One", "x\nfoo: bar", None):
        with pytest.raises(docstore.DocRefused) as x:
            env.store.withdraw("wire-fees", bad)
        assert x.value.reason == "invalid document"
    assert (env.approved / "wire-fees.md").exists()


def test_withdraw_holds_the_store_lock(env, monkeypatch):
    approved_doc(env)
    held, real = [], docfiles.sync_dirs
    monkeypatch.setattr(docfiles, "sync_dirs", lambda *dirs: (held.append(env.store.lock.locked()), real(*dirs)))
    env.store.withdraw("wire-fees", "admin.one")
    assert held == [True]


def test_upload_refuses_a_withdrawn_name(env):
    approved_doc(env)
    withdraw(env)
    assert env.up().json() == {"detail": "already exists"}
    env.up(name="spare.md")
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
    assert (env.approved / "wire-fees.md").exists()


def test_withdraw_logs_who_never_the_refused_id(env, caplog):
    approved_doc(env)
    with caplog.at_level("INFO", logger="synapse.knowledge"):
        withdraw(env, "zz-not-here")
        withdraw(env)
    assert "document withdraw refused reason=not found" in caplog.text and "zz-not-here" not in caplog.text
    assert "document withdrawn id=wire-fees by=admin.one" in caplog.text


def test_recovery_drops_a_sidecar_left_without_its_move(tmp_path):
    """A crash after the sidecar is written and before the move, or one after a rollback's move back: the document is approved."""
    approved_dir, withdrawn_dir = tmp_path / "data" / "approved", tmp_path / "data" / "withdrawn"
    approved_dir.mkdir(parents=True)
    withdrawn_dir.mkdir()
    write(approved_dir, "wire-fees", "public", GOOD)
    (withdrawn_dir / "wire-fees.withdrawn.json").write_text('{"withdrawn_by": "admin.one", "withdrawn_at": "2026-11-24T10:00:00Z"}')
    (withdrawn_dir / ".wire-fees.withdrawn.tmp").write_text("{")
    e = build(tmp_path)
    assert list(withdrawn_dir.iterdir()) == []
    g = e("GET", "/documents/wire-fees").json()
    assert g["status"] == "approved" and g["withdrawn_by"] is None


def test_a_bad_sidecar_reads_as_null_never_an_error(env):
    approved_doc(env)
    withdraw(env)
    (env.withdrawn / "wire-fees.withdrawn.json").write_text('{"withdrawn_by": "Evil Name\\n", "withdrawn_at": "yesterday"}')
    g = env("GET", "/documents/wire-fees")
    assert g.status_code == 200 and g.json()["status"] == "withdrawn" and g.json()["withdrawn_by"] is None and g.json()["withdrawn_at"] is None
    (env.withdrawn / "wire-fees.withdrawn.json").write_text("not json")
    assert env("GET", "/documents/wire-fees").json()["withdrawn_by"] is None
    assert {x["id"]: x["status"] for x in env("GET", "/documents").json()["documents"]}["wire-fees"] == "withdrawn"


def test_a_withdrawn_file_with_its_sidecar_reads_as_withdrawn_after_a_restart(tmp_path, monkeypatch):
    """The move is the commit point: once the file is in withdrawn/ (sidecar already beside it) a restart lists it as withdrawn."""
    from fastapi.testclient import TestClient
    withdrawn_dir = tmp_path / "data" / "withdrawn"
    withdrawn_dir.mkdir(parents=True)
    write(withdrawn_dir, "giraffe-fees", "public", "# Giraffe fees\n\nThe giraffe surcharge is eight pounds.\n")
    (withdrawn_dir / "giraffe-fees.withdrawn.json").write_text('{"withdrawn_by": "admin.one", "withdrawn_at": "2026-11-24T10:00:00Z"}')
    client = TestClient(_prod_app(tmp_path, monkeypatch))
    g = client.get("/documents/giraffe-fees", headers={"Authorization": f"Bearer {TOKEN}"}).json()
    assert g["status"] == "withdrawn" and g["withdrawn_by"] == "admin.one" and g["withdrawn_at"] == "2026-11-24T10:00:00Z"


def test_a_leftover_draft_does_not_hide_the_approved_file_from_withdraw(env):
    approved_doc(env)
    env.up(name="spare.md")
    (env.drafts / "spare.md").rename(env.drafts / "wire-fees.md")
    assert withdraw(env).status_code == 200
    assert (env.withdrawn / "wire-fees.md").exists()


def test_a_sync_and_rollback_double_fault_leaves_the_file_withdrawn(env, monkeypatch):
    """The folder sync fails and the move back fails (approved/ read-only): the file stays withdrawn."""
    approved_doc(env)
    fail_sync(monkeypatch, before=lambda: env.approved.chmod(0o500))
    try:
        with pytest.raises(docstore.DocRefused) as x:
            env.store.withdraw("wire-fees", "admin.one")
    finally:
        env.approved.chmod(0o700)
    assert x.value.reason == "rollback failed"
    g = env("GET", "/documents/wire-fees").json()
    assert g["status"] == "withdrawn" and g["withdrawn_by"] == "admin.one"


def test_a_withdraw_double_fault_through_the_route_is_503_and_logged_once(env, monkeypatch, caplog):
    approved_doc(env)
    fail_sync(monkeypatch, before=lambda: env.approved.chmod(0o500))
    try:
        with caplog.at_level("INFO", logger="synapse.knowledge"):
            r = withdraw(env)
    finally:
        env.approved.chmod(0o700)
    assert (r.status_code, r.json()) == (503, {"detail": "rollback failed"})
    assert [x.getMessage() for x in caplog.records if x.levelname == "ERROR"] == ["document withdraw rollback failed id=wire-fees"]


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


def test_withdraw_and_approve_sync_the_file_then_the_folders(env, monkeypatch):
    env.up()
    env.withdrawn.mkdir(parents=True)
    env.approved.mkdir(parents=True)
    seen = _durability_trace(env, monkeypatch)
    env.store.approve("wire-fees", "admin.one")
    assert seen == ["fsync file", "replace wire-fees.md", "fsync approved/"]
    seen.clear()
    env.store.withdraw("wire-fees", "admin.one")
    assert seen == ["fsync file", "replace wire-fees.withdrawn.json", "replace wire-fees.md", "fsync withdrawn/", "fsync approved/"]


def test_withdraw_ids_are_never_paths_even_when_they_reach_a_real_file(env):
    """approved/../../bank/bank-doc.md and the others below all resolve to real files: only the id check stops them."""
    approved_doc(env)
    env.up(name="spare.md")
    for doc_id in ("../../bank/bank-doc", "../drafts/spare", "../approved/wire-fees", "./wire-fees"):
        assert (env.approved / f"{doc_id}.md").is_file(), doc_id
        with pytest.raises(docstore.DocRefused) as x:
            env.store.withdraw(doc_id, "admin.one")
        assert x.value.reason == "not found", doc_id
    assert (env.bank / "bank-doc.md").is_file() and (env.drafts / "spare.md").is_file() and (env.approved / "wire-fees.md").is_file()
    assert not env.withdrawn.exists()


def test_a_withdraw_that_succeeded_answers_even_if_the_file_cannot_be_read_back(env, monkeypatch, caplog):
    approved_doc(env)
    monkeypatch.setattr(docfiles, "file_meta", lambda path: (_ for _ in ()).throw(OSError("gone")))
    with caplog.at_level("INFO", logger="synapse.knowledge"):
        r = withdraw(env)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["id"] == "wire-fees" and d["status"] == "withdrawn" and d["withdrawn_by"] == "admin.one" and STAMP.fullmatch(d["withdrawn_at"])
    assert any(r.levelname == "ERROR" and r.getMessage() == "document withdrawn but not readable id=wire-fees" for r in caplog.records)


def test_a_failed_sidecar_cleanup_after_a_good_move_back_is_still_write_failed(env, monkeypatch, caplog):
    approved_doc(env)
    real = Path.unlink

    def unlink(self, missing_ok=False):
        if self.name.endswith(docstore.SIDECAR):
            raise PermissionError("no")
        return real(self, missing_ok=missing_ok)
    monkeypatch.setattr(Path, "unlink", unlink)
    fail_sync(monkeypatch)
    with caplog.at_level("INFO", logger="synapse.knowledge"), pytest.raises(docstore.DocRefused) as x:
        env.store.withdraw("wire-fees", "admin.one")
    monkeypatch.setattr(Path, "unlink", real)
    assert x.value.reason == "write failed"
    assert (env.approved / "wire-fees.md").exists() and env("GET", "/documents/wire-fees").json()["status"] == "approved"
    assert [x.getMessage() for x in caplog.records if x.levelname == "ERROR"] == ["document withdraw sidecar left id=wire-fees"]

