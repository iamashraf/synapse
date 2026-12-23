"""The path to several knowledge providers: citetrail first, citemind behind it, citesearch off until enabled. Config, route order, relay and secrets."""
import asyncio
import re
import tomllib

import pytest

from synapse.providers.secrets import ConfigError

from synapse.egress.proxy import Policy
from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import DEFAULT_FILE, Route, load_grounding
from synapse.knowledge.settings import RetrievalSettings
from synapse.redteam.ground_fakes import CAPS, FakeProvider, Reply
from tests.test_stack_ground import TEXT, base, mtls_overlay
from tests.test_stack_studio import run as stack_run

HOST_FILE = DEFAULT_FILE.with_name("grounding.host.toml")
ASK = gr.Ask("what does a SWIFT payment cost", "unverified", None, "shared", RetrievalSettings())


def test_the_shipped_file_has_citetrail_and_citemind_and_no_citesearch():
    cfg = load_grounding(DEFAULT_FILE)
    assert list(cfg.providers) == ["citetrail", "citemind"]
    t, m = cfg.providers["citetrail"], cfg.providers["citemind"]
    assert m.url == "https://ground-relay:8730" and (m.peer, m.server_name) == (t.peer, t.server_name)   # the same identity pattern
    assert m.write_tls_dir == t.write_tls_dir   # the one knowledge-ingest certificate
    assert len({t.secret_file, t.write_secret_file, m.secret_file, m.write_secret_file}) == 4   # four bearers, none shared
    assert m.timeout_s == 2.0 and t.timeout_s == 5.0


@pytest.mark.parametrize("f", [DEFAULT_FILE, HOST_FILE])
def test_the_default_route_is_citetrail_alone_and_the_fallback_is_a_one_line_enable(f, tmp_path):
    (r,) = load_grounding(f).route
    assert (r.primary, r.fallback) == ("citetrail", [])
    line = '# fallback = ["citemind"]'
    assert f.read_text().count(line) == 1 and "Enable the citemind fallback" in line + f.read_text()
    on = tmp_path / "grounding.toml"
    on.write_text(f.read_text().replace(line, 'fallback = ["citemind"]'))
    (r,) = load_grounding(on).route
    assert r.fallback == ["citemind"]


def test_the_host_file_reaches_citemind_directly_with_the_repo_relative_paths():
    m = load_grounding(HOST_FILE).providers["citemind"]
    assert m.url == "https://127.0.0.1:8730" and m.secret_file == ".secrets/knowledge/citemind_token"
    assert (m.write_secret_file, m.write_tls_dir) == (".secrets/knowledge/citemind_write_token", ".pki/live/knowledge-ingest-client")


@pytest.mark.parametrize("f", [DEFAULT_FILE, HOST_FILE])
def test_the_disabled_citesearch_block_is_config_only_to_enable(f, tmp_path):
    text = f.read_text()
    assert "[providers.citesearch]" not in text.replace("# [providers.citesearch]", "")   # off by default
    block = re.search(r"^# \[providers\.citesearch\]\n(?:# .*\n)+", text, re.MULTILINE).group(0)
    on = "".join(ln[2:] + "\n" for ln in block.splitlines())
    assert "8740" in block
    enabled = tmp_path / "grounding.toml"
    enabled.write_text(text.replace(block, on).replace('# fallback = ["citemind"]', 'fallback = ["citemind", "citesearch"]'))
    cfg = load_grounding(enabled)
    assert list(cfg.providers) == ["citetrail", "citemind", "citesearch"] and cfg.route[0].fallback == ["citemind", "citesearch"]
    assert cfg.providers["citesearch"].peer == "ground-provider-citesearch"   # its own server identity, not the one citetrail and citemind share
    tomllib.loads(text)


def shipped_router(a: FakeProvider, b: FakeProvider) -> gr.GroundRouter:
    """The shipped route over two fakes standing in for citetrail and citemind."""
    def mk(n, f, t):
        return gr.RemoteProvider(n, GroundClient(f.url, "t"), timeout_s=t, judges=n == "citetrail")   # as shipped: citemind has a score gate only

    ps = {"citetrail": mk("citetrail", a, 5.0), "citemind": mk("citemind", b, 2.0)}
    return gr.GroundRouter(ps, [Route(primary="citetrail", fallback=["citemind"])])   # the route a person gets by enabling the line


def test_citetrail_unavailable_falls_to_citemind_and_a_none_from_citetrail_is_final():
    a, b = FakeProvider(), FakeProvider()
    b.caps = Reply(payload=CAPS | {"supports": {"low_confidence": True}})   # a citemind that declares its gate; with none declared its found is not used (test_ground_evidence)
    try:
        a.reply = Reply(503)
        out = asyncio.run(shipped_router(a, b).search(ASK, 6.3))
        assert (out.by, out.primary_error) == ("citemind", "http_503") and len(b.calls) == 1
        a2, b2 = FakeProvider(), FakeProvider()
        b2.caps = b.caps
        a2.reply = Reply(payload={"status": "none", "evidence": [], "index_version": "v1", "provider": {"name": "fake", "version": "1"}})
        out = asyncio.run(shipped_router(a2, b2).search(ASK, 6.3))
        assert out.by == "citetrail" and out.result.passages == [] and b2.calls == []
        a2.close(), b2.close()
    finally:
        a.close(), b.close()


def test_citetrail_at_its_cap_leaves_citemind_inside_the_search_budget():
    """Worst case on the shipped numbers: citetrail's 5.0 s cap, then citemind gets what is left, never past SEARCH_BUDGET_S."""
    left = gr.SEARCH_BUDGET_S - (5.0 + gr.GRACE_S) - gr.GRACE_S   # the client sends deadline + grace, so a hung citetrail takes 5.1 s
    assert 1.0 < left < load_grounding(DEFAULT_FILE).providers["citemind"].timeout_s   # about 1.1 s: citemind's deadline is cut to it


def test_the_relay_forwards_the_three_ports_and_each_url_matches_one():
    forwards = Policy.from_env(mtls_overlay()["services"]["ground-relay"]["environment"]).forwards
    assert forwards == {p: ("host.containers.internal", p) for p in (8720, 8730, 8740)}   # citesearch's forward exists though its entry is commented
    for e in load_grounding(DEFAULT_FILE).providers.values():
        assert int(e.url.rsplit(":", 1)[1]) in forwards and e.url.startswith("https://ground-relay:")


def test_citemind_bearers_are_mounted_into_knowledge_alone_and_named_in_the_file():
    m = load_grounding(DEFAULT_FILE).providers["citemind"]
    for secret, path in (("knowledge_citemind_token", m.secret_file), ("knowledge_citemind_write_token", m.write_secret_file)):
        assert path == f"/run/secrets/{secret}" and secret in base()["services"]["knowledge"]["secrets"]
        assert base()["secrets"][secret]["file"].endswith("/knowledge/" + secret.removeprefix("knowledge_"))
        assert [n for n, s in base()["services"].items() if secret in s.get("secrets", [])] == ["knowledge"]


def test_citesearch_bearers_are_mounted_into_knowledge_alone_and_the_file_names_the_read_one_when_enabled():
    for secret in ("knowledge_citesearch_token", "knowledge_citesearch_write_token"):
        assert secret in base()["services"]["knowledge"]["secrets"]
        assert base()["secrets"][secret]["file"].endswith("/knowledge/" + secret.removeprefix("knowledge_"))
        assert [n for n, s in base()["services"].items() if secret in s.get("secrets", [])] == ["knowledge"]
    assert "/run/secrets/knowledge_citesearch_token" in DEFAULT_FILE.read_text()   # in the commented block: the mount path the enabled entry reads


@pytest.mark.parametrize("who", ["citemind", "citesearch"])
def test_a_score_gated_providers_tokens_are_made_0600_distinct_never_printed_and_kept(tmp_path, who):
    r, _ = stack_run(tmp_path, call=f"ensure_knowledge_{who}_tokens")
    d = tmp_path / "root" / ".secrets" / "knowledge"
    names = (f"{who}_token", f"{who}_write_token")
    read, write = (d / names[0]).read_text().strip(), (d / names[1]).read_text().strip()
    assert r.returncode == 0 and re.fullmatch(r"[0-9a-f]{48}", read) and re.fullmatch(r"[0-9a-f]{48}", write) and read != write
    assert all((d / n).stat().st_mode & 0o777 == 0o600 for n in names) and read + write not in r.stdout + r.stderr
    stack_run(tmp_path, call=f"ensure_knowledge_{who}_tokens")
    assert (d / names[0]).read_text().strip() == read


@pytest.mark.parametrize("who", ["citemind", "citesearch"])
def test_every_place_that_makes_the_citetrail_tokens_makes_the_score_gated_ones(who):
    rows = TEXT.splitlines()
    calls = [i for i, ln in enumerate(rows) if "ensure_knowledge_ground_write_token" in ln and not ln.startswith("ensure_knowledge_ground_write_token()")]
    assert len(calls) >= 5
    assert all(f"ensure_knowledge_{who}_tokens" in rows[i] or f"ensure_knowledge_{who}_tokens" in rows[i + 1] for i in calls)
    assert f'"$SECRETS_DIR/knowledge/{who}_write_token"' in TEXT   # the mode check lists it


def two_providers(tmp_path, a, b, *, fallback=True, with_b_token=True):
    token = tmp_path / "t"
    token.write_text("secret-token")
    token.chmod(0o600)
    gone = tmp_path / "gone"
    text = (f'[providers.p0]\nurl = "{a.url}"\nsecret_file = "{token}"\njudges = true\n[providers.p1]\nurl = "{b.url}"\nsecret_file = "{token if with_b_token else gone}"\n'
            f'[[route]]\nprimary = "p0"\n' + ('fallback = ["p1"]\n' if fallback else ""))
    (tmp_path / "grounding.toml").write_text(text)
    return tmp_path / "grounding.toml"


def test_a_provider_no_route_names_needs_none_of_its_files_and_is_not_built(tmp_path):
    a, b = FakeProvider(), FakeProvider()
    try:
        r = gr.from_file(two_providers(tmp_path, a, b, fallback=False, with_b_token=False), {})
        assert list(r.providers) == ["p0"]
        with pytest.raises(ConfigError, match="providers.p1"):   # named by a route, its token file is needed
            gr.from_file(two_providers(tmp_path, a, b, fallback=True, with_b_token=False), {})
    finally:
        a.close(), b.close()


def test_fallbacks_false_builds_the_primaries_alone_and_asks_no_other_provider(tmp_path):
    a, b = FakeProvider(), FakeProvider()
    try:
        a.reply = Reply(503)
        f = two_providers(tmp_path, a, b, with_b_token=False)
        r = gr.from_file(f, {}, fallbacks=False)   # p1's token file is missing: not read
        assert list(r.providers) == ["p0"] and r.routes[0].fallback == []
        with pytest.raises(Exception, match="http_503|unavailable"):
            asyncio.run(r.search(ASK, 6.3))
        assert b.calls == []
    finally:
        a.close(), b.close()


def test_provider_search_tells_on_served_who_answered_and_the_hook_may_refuse_the_answer(tmp_path):
    from synapse.evals.answers import provider_search
    from synapse.knowledge.ground.mapping import Unavailable
    from tests.test_eval_provider_search import count_words
    a, b = FakeProvider(), FakeProvider()
    b.caps = Reply(payload=CAPS | {"supports": {"low_confidence": True}})   # the fallback declares its gate, else its found is not used
    try:
        a.reply = Reply(503)
        r = gr.from_file(two_providers(tmp_path, a, b), {})
        seen = []
        search = provider_search(r, count_words, 300, asyncio.new_event_loop(), seen.append)
        search("what does a SWIFT payment cost")
        search("what does a SWIFT payment cost")   # the second is a cache hit: still p1's answer
        assert seen == ["p1", "p1"] and len(b.calls) == 1   # p1 was asked once: the second answer came from the cache

        def refuse(by):
            raise Unavailable("fallback_answered")
        with pytest.raises(Unavailable, match="fallback_answered"):
            provider_search(r, count_words, 300, asyncio.new_event_loop(), refuse)("what does a SWIFT payment abroad cost")
    finally:
        a.close(), b.close()


DOC = (DEFAULT_FILE.parent.parent / "docs" / "tech" / "ground-provider.md").read_text()
ENABLE = DOC.split("### Enable the citemind fallback")[1].split("### Order and latency")[0]


def test_the_enable_steps_name_commands_and_settings_that_exist():
    root = DEFAULT_FILE.parent.parent
    assert "scripts/stack.sh recreate knowledge ground-relay" in ENABLE and "scripts/stack.sh ingest-bank" in ENABLE
    assert "ingest-bank) ingest_bank ;;" in TEXT and "recreate)" in TEXT
    assert "--dry-run" in (root / "synapse/knowledge/sync/bank.py").read_text()
    assert "KNOWLEDGE_DOCS" in (root / "synapse/knowledge/doc_routes.py").read_text() and "KNOWLEDGE_DOCS=" in ENABLE
    served = re.search(r"\$\{KNOWLEDGE_CORPUS_DIR:-\.\./([^}]+)}", (root / "deploy/compose.yaml").read_text()).group(1)
    assert served in ENABLE   # the served corpus the doc seeds from is the one compose mounts
    assert 'primary = "citemind"' in ENABLE   # the seeding route holds citemind alone: nothing goes to citetrail
    assert "--allow-fallback" in (root / "scripts/eval_gate.py").read_text() and "--set heldout" in DOC
