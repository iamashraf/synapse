"""Tags on upload: an upload may carry tags from the closed set, so a tagged search (Products and loans) finds it."""
import pytest
from test_knowledge_documents import GOOD, b64, build

import seeded
from synapse.knowledge import docstore
from synapse.knowledge.docstore import DocStore

Q = "outbound wire forty two pounds"
PRODUCTS_LOANS_TAGS = tuple(seeded.activeset().agents["products_loans"][1].knowledge_tags)


@pytest.fixture
def env(tmp_path):
    return build(tmp_path)


def up(env, tags, name="wire-fees.md"):
    body = {"filename": name, "content_b64": b64(GOOD), "audience": "verified"} | ({} if tags is None else {"tags": tags})
    return env("POST", "/documents", json_body=body)


def tagged_search(env, tags):
    r = env("POST", "/search", peer="agent", bearer="callbearer", json_body={"call_id": "c1", "query": Q, "tier": "verified", "tags": list(tags)})
    return [p["passage_id"].split("#")[0] for p in r.json()["passages"]]


def approve(env, doc_id="wire-fees"):
    assert env("POST", f"/documents/{doc_id}/approve", json_body={"approved_by": "admin.one"}).status_code == 200


def test_a_tagged_upload_is_found_by_the_products_and_loans_tags(env):
    r = up(env, ["mortgages", "lending", "lending"])
    assert r.status_code == 200, r.text
    assert r.json()["tags"] == ["lending", "mortgages"]
    assert "tags: lending, mortgages\n" in (env.drafts / "wire-fees.md").read_text()
    approve(env)
    assert "wire-fees" in tagged_search(env, PRODUCTS_LOANS_TAGS)
    assert env("GET", "/documents/wire-fees").json()["tags"] == ["lending", "mortgages"]
    assert {d["id"]: d["tags"] for d in env("GET", "/documents").json()["documents"]}["wire-fees"] == ["lending", "mortgages"]


@pytest.mark.parametrize("tags", [None, []])
def test_an_untagged_upload_stays_out_of_a_tagged_search(env, tags):
    assert up(env, tags).status_code == 200
    approve(env)
    assert "wire-fees" not in tagged_search(env, PRODUCTS_LOANS_TAGS)
    assert "tags:" not in (env.approved / "wire-fees.md").read_text()
    assert env("GET", "/documents/wire-fees").json()["tags"] == []


@pytest.mark.parametrize("tags", [["loans"], ["Lending"], "lending", [1], ["lending\nscope: x"], ["lending"] * 11])
def test_a_tag_outside_the_closed_set_is_refused_at_the_route(env, tags):
    r = up(env, tags)
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"}
    assert not env.drafts.exists()


@pytest.mark.parametrize("tags", [("loans",), ("lending\nscope: general_help",), ("lending,scope",), ("",)])
def test_the_store_checks_tags_itself(tmp_path, tags):
    """The argv to the parse child becomes a front matter line: a newline would add a key, so the store refuses anything outside the set."""
    e = build(tmp_path)
    store = DocStore(e.bank, e.drafts, e.approved, e.withdrawn)
    with pytest.raises(docstore.DocRefused) as x:
        store.upload("wire-fees.md", b64(GOOD), "verified", __import__("datetime").date(2026, 11, 27), tags)
    assert x.value.reason == "invalid document"
    assert not (e.drafts / "wire-fees.md").exists()


def test_every_product_document_is_inside_the_products_and_loans_tags():
    """Its prompt answers accounts, savings, cards, loans and mortgages: a product document outside its tags can never be cited
    (the current account and Premier documents carry only "accounts")."""
    import re
    from pathlib import Path
    from synapse.evals.answers import PRODUCT_PREFIXES
    docs = Path(__file__).resolve().parent.parent / "seed" / "sample-bank" / "knowledge" / "docs"
    outside = [p.stem for p in docs.glob("*.md") if p.stem.startswith(PRODUCT_PREFIXES)
               and not set(re.search(r"^tags: (.*)$", p.read_text(), re.M).group(1).split(", ")) & set(PRODUCTS_LOANS_TAGS)]
    assert outside == []
