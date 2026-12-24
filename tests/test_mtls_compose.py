"""mTLS between services in compose: an overlay behind STACK_MTLS=1, off by default. Parses and runs scripts only; starts nothing."""
import hashlib
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
OVERLAY = DEPLOY / "compose.mtls.yaml"
PROOF = DEPLOY / "compose.mtls-proof.yaml"
STACK = ROOT / "scripts" / "stack.sh"


def services(path):
    return yaml.safe_load(path.read_text())["services"]


def compose_args(flag: str | None, tmp_path, demo: str | None = None) -> list[str]:
    """Run stack.sh's own compose() with a fake podman that prints its arguments; the real function is the code under test."""
    body = re.search(r"^compose\(\) \{.*?^\}", STACK.read_text(), re.S | re.M).group(0)
    fake = tmp_path / "podman"
    fake.write_text('#!/bin/sh\nfor a in "$@"; do echo "$a"; done\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    env.pop("STACK_MTLS", None)
    env.pop("STACK_DEMO", None)
    if flag is not None:
        env["STACK_MTLS"] = flag
    if demo is not None:
        env["STACK_DEMO"] = demo
    out = subprocess.run(["bash", "-c", f"ROOT=/r ENV_FILE=/r/.env\n{body}\ncompose up"], env=env, capture_output=True, text=True, check=True)
    return out.stdout.split()



@pytest.mark.parametrize("flag", [None, "0", ""])
def test_flag_off_compose_call_is_exactly_the_base_file(flag, tmp_path):
    assert compose_args(flag, tmp_path) == ["compose", "--env-file", "/r/.env", "-f", "/r/deploy/compose.yaml", "--profile", "langfuse", "up"]


def test_flag_on_layers_the_overlay_after_the_base(tmp_path):
    a = compose_args("1", tmp_path)
    assert a.index("/r/deploy/compose.yaml") < a.index("/r/deploy/compose.mtls.yaml") and a[-1] == "up"


# The default files are pinned by content, not by commit. After a deliberate change, re-pin: run
#   shasum -a 256 deploy/compose.yaml deploy/livekit.yaml
# and paste the two digests below.
PINNED = {
    "deploy/compose.yaml": "12a8ba6b422f8187dd7438cd1b103351b25d62caa25bd84881e8928871256ddc",
    "deploy/livekit.yaml": "6c155889746020d40bb270984c247a9432ee0ad60d6cedb5ef44060cbccc129f",
}


@pytest.mark.parametrize("path", PINNED)
def test_base_files_match_their_pinned_digest(path):
    got = hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
    assert got == PINNED[path], f"{path} changed: if on purpose, re-pin with shasum -a 256 {path}; the mTLS wiring must live in the overlay"


def test_overlay_only_adds_or_overrides_and_removes_no_base_service():
    text = OVERLAY.read_text()
    assert "!reset" not in text and "!override" not in text
    base, over = services(DEPLOY / "compose.yaml"), services(OVERLAY)
    assert set(over) - set(base) <= {"livekit-tls", "langfuse-tls", "stt-relay", "ground-relay", "grafana-tls"}


def test_stack_sh_mtls_steps_are_all_behind_the_flag():
    text = STACK.read_text()
    for line in text.splitlines():
        if "mtls_prepare" in line and "mtls_prepare()" not in line:
            assert line.strip().startswith('[ "${STACK_MTLS:-0}" = 1 ] &&'), line
    assert text.count('"${STACK_MTLS:-0}" = 1') >= 4



def run_stack(flag, tmp_path, *args):
    fake = tmp_path / "podman"
    fake.write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/podman.calls\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    env.pop("STACK_MTLS", None)
    if flag is not None:
        env["STACK_MTLS"] = flag
    return subprocess.run(["sh", str(STACK), *args], env=env, capture_output=True, text=True)


@pytest.mark.parametrize("flag", ["true", "yes", "on", "01", "", " 1", "1 ", "TRUE", "2"])
def test_junk_flag_stops_before_any_container_starts(flag, tmp_path):
    r = run_stack(flag, tmp_path, "up")
    assert r.returncode == 1 and "STACK_MTLS must be unset, 0 or 1" in r.stderr, (r.returncode, r.stderr)
    assert not (tmp_path / "podman.calls").exists()


@pytest.mark.parametrize("flag", [None, "0", "1"])
def test_valid_flag_passes_the_check(flag, tmp_path):
    r = run_stack(flag, tmp_path, "nosuchcommand")
    assert r.returncode == 64 and "STACK_MTLS" not in r.stderr.replace("STACK_MTLS=1 layers", "")



SERVERS = ("callstate", "memory", "knowledge", "tts")
OWNER = {"livekit-tls": "livekit", "langfuse-web": "langfuse", "langfuse-worker": "langfuse", "langfuse-tls": "langfuse", "grafana-tls": "grafana", "console": "console"}
EXTRA_OWNER = {"console": "staff-gateway"}


def test_overlay_gives_each_server_its_own_folders_read_only():
    s = services(OVERLAY)
    for name in SERVERS:
        vols = s[name]["volumes"]
        assert any(v.endswith(f"/live/{name}-server:/run/synapse/tls/server:ro") for v in vols), name
        assert any(v.endswith(f"/live/{name}-client:/run/synapse/tls/client:ro") for v in vols), name
        assert s[name]["environment"]["TLS_SERVER_DIR"] == "/run/synapse/tls/server"
    for name, d in s.items():
        for v in d.get("volumes", []):
            if "/live/" in v:
                assert v.endswith(":ro") and (f"/live/{OWNER.get(name, name)}-" in v or f"/live/{EXTRA_OWNER.get(name)}-" in v), (name, v)


def test_the_worker_mounts_only_its_one_client_identity():
    a = services(OVERLAY)["agent"]
    assert [v for v in a["volumes"] if "/live/" in v] == ["${SYNAPSE_PKI_DIR:-../.pki}/live/agent-client:/run/synapse/tls/client:ro"]
    assert not [k for k in a["environment"] if k.startswith("SYNAPSE_AGENT_")]


def test_every_wired_client_has_a_client_folder_and_an_https_callstate_url():
    s = services(OVERLAY)
    for name in ("memory", "knowledge", "console", "agent", "observer"):
        env = s[name]["environment"]
        assert env["TLS_CLIENT_DIR"]
        assert env["CONSOLE_CALLSTATE_URL" if name == "console" else "CALLSTATE_URL"] == "https://callstate:8803"
    for name, d in s.items():
        for k, v in d.get("environment", {}).items():
            assert not str(v).startswith(("http://", "ws://")), (name, k)


def test_callstate_reaches_memory_over_https_with_its_client_folder():
    env = services(OVERLAY)["callstate"]["environment"]
    assert env["MEMORY_URL"] == "https://memory:8801" and env["TLS_CLIENT_DIR"]


def test_health_checks_are_tls_probes_not_plain_http():
    s = services(OVERLAY)
    for name in SERVERS:
        t = s[name]["healthcheck"]["test"]
        assert "synapse.tls.probe" in t and t[t.index("synapse.tls.probe") + 1].startswith("https://127.0.0.1:"), name


def test_overlay_adds_no_published_ports_and_livekit_uses_its_own_config():
    s = services(OVERLAY)
    assert not [n for n, d in s.items() if "ports" in d]
    assert "./livekit.mtls.yaml:/etc/livekit.yaml:ro" in s["livekit"]["volumes"]
    cfg = yaml.safe_load((DEPLOY / "livekit.mtls.yaml").read_text())
    assert cfg["port"] == 7880 and cfg["bind_addresses"] == ["127.0.0.1"]
    rest = lambda c: {k: v for k, v in c.items() if k not in ("port", "bind_addresses")}  # noqa: E731
    assert rest(cfg) == rest(yaml.safe_load((DEPLOY / "livekit.yaml").read_text()))


def test_overlay_only_adds_one_service_to_the_base():
    assert set(services(OVERLAY)) - set(services(DEPLOY / "compose.yaml")) == {"livekit-tls", "langfuse-tls", "stt-relay", "ground-relay", "grafana-tls"}


def test_grafana_tls_sidecar_owns_the_published_port_under_mtls():
    over, base = services(OVERLAY), services(DEPLOY / "compose.yaml")
    g, side = over["grafana"], over["grafana-tls"]
    assert base["grafana"]["ports"] == ["127.0.0.1:3301:3000/tcp"] and "ports" not in g and "ports" not in side
    assert g["environment"]["GF_SERVER_HTTP_ADDR"] == "127.0.0.1" and g["environment"]["GF_SERVER_HTTP_PORT"] == "3001"
    # the base file's variable path (CONSOLE_TRACE_URL, which stack.sh makes https under mTLS), only the fallback scheme differs
    assert g["environment"]["SYNAPSE_TRACE_URL"] == "${CONSOLE_TRACE_URL:-https://127.0.0.1:3000}"
    assert services(DEPLOY / "compose.yaml")["grafana"]["environment"]["SYNAPSE_TRACE_URL"] == "${CONSOLE_TRACE_URL:-http://127.0.0.1:3000}"
    assert g["environment"]["GF_SERVER_ROOT_URL"] == "https://127.0.0.1:3301/" and g["environment"]["GF_SECURITY_COOKIE_SECURE"] == "true"
    assert "127.0.0.1:3001/api/health" in " ".join(g["healthcheck"]["test"])
    assert side["profiles"] == ["otel"] and side["network_mode"] == "service:grafana" and side["image"] == "localhost/synapse-app:latest"
    assert side["command"] == ["python", "-m", "synapse.tls.proxy", "--upstream", "127.0.0.1:3001", "--listen", "0.0.0.0:3000:/run/synapse/tls/server"]
    assert side["volumes"] == ["${SYNAPSE_PKI_DIR:-../.pki}/live/grafana-server:/run/synapse/tls/server:ro"]
    t = side["healthcheck"]["test"]
    assert t[t.index("synapse.tls.probe") + 1] == "https://127.0.0.1:3000/api/health" and t[t.index("--server-name") + 1] == "127.0.0.1" and "--no-client-cert" in t
    assert side["depends_on"] == {"grafana": {"condition": "service_healthy"}}
    hardened = ("read_only", "cap_drop", "security_opt", "pull_policy", "cpus")
    assert {k: side[k] for k in hardened} == {k: over["langfuse-tls"][k] for k in hardened}


def test_no_key_material_in_the_overlay():
    text = OVERLAY.read_text()
    assert "PRIVATE KEY" not in text
    assert all(text[max(0, m.start() - 30):m.start()].endswith("/run/synapse/tls/server/") or text[max(0, m.start() - 30):m.start()].endswith("/run/synapse/tls/client/")
               for m in re.finditer("tls[.]key", text)), "tls.key only as a path inside a mounted folder"



@pytest.mark.parametrize("name", ["callstate", "memory"])
def test_proof_compose_matches_the_overlay_tls_wiring(name):
    ov, pf = services(OVERLAY)[name], services(PROOF)[name]
    for k in ("TLS_SERVER_DIR", "TLS_CLIENT_DIR", "TLS_RELOAD_SECONDS", "CALLSTATE_URL"):
        assert pf["environment"].get(k) == ov["environment"].get(k), k
    assert pf["healthcheck"]["test"] == ov["healthcheck"]["test"]
    folders = lambda vs: sorted(v.split("/live/")[1] for v in vs if "/live/" in v)  # noqa: E731
    assert folders(pf["volumes"]) == folders(ov["volumes"])


def test_proof_is_its_own_project_on_unused_loopback_ports():
    taken = {"8800", "8900", "9980", "9981", "9982", "3000", "8711"}
    for d in services(PROOF).values():
        for p in d.get("ports", []):
            parts = p.split(":")
            assert parts[0] == "127.0.0.1" and parts[1] not in taken
    assert yaml.safe_load(PROOF.read_text())["name"] == "synapse-mtls-test"


def test_console_client_uses_mtls_transport_on_https_and_stays_plain_on_http(tmp_path, monkeypatch):
    from synapse.console.callstate_client import HttpCallState
    from synapse.tls.client import AsyncRotatingTransport
    from tests.tlsutil import NOW, make_pki
    make_pki(tmp_path, NOW)
    monkeypatch.setenv("TLS_CLIENT_DIR", str(tmp_path / "live" / "console-client"))
    assert isinstance(HttpCallState("https://callstate:8803", staff_token="x" * 32).client._transport, AsyncRotatingTransport)
    assert not isinstance(HttpCallState("http://callstate:8800", staff_token="x" * 32).client._transport, AsyncRotatingTransport)


def test_agent_trusts_the_local_ca_for_outbound_tls():
    assert services(OVERLAY)["agent"]["environment"]["SSL_CERT_FILE"] == "/run/synapse/tls/client/trust.pem"


def _hostport(url):
    return re.search(r"^wss?://([^/;\s]+)", url).group(1)


@pytest.mark.parametrize("path,scheme", [(DEPLOY / "compose.yaml", "ws"), (OVERLAY, "wss"), (PROOF, "wss")])
def test_livekit_ws_url_matches_the_customer_csp_and_scheme(path, scheme):
    """The browser gets LIVEKIT_WS_URL from call-state; the customer page CSP must allow that exact host:port in connect-src."""
    from synapse.customer.app import _STRICT
    csp = re.search(r"connect-src ([^;]*)", _STRICT).group(1).split()
    url = services(path)["callstate"]["environment"]["LIVEKIT_WS_URL"]
    assert url.split("://")[0] == scheme
    assert _hostport(url) in [_hostport(x) for x in csp if "://" in x]



DEMO = DEPLOY / "compose.demo.yaml"
DEMO_MTLS = DEPLOY / "compose.demo-mtls.yaml"


def test_demo_mtls_customer_gets_the_wss_livekit_url_for_its_csp():
    wss = services(OVERLAY)["callstate"]["environment"]["LIVEKIT_WS_URL"]
    assert services(DEMO_MTLS)["customer"]["environment"]["LIVEKIT_WS_URL"] == "${CALLER_LIVEKIT_WS_URL:-" + wss + "}"


def test_demo_and_mtls_layer_the_demo_mtls_file_last(tmp_path):
    a = compose_args("1", tmp_path, demo="1")
    order = [a.index(f"/r/deploy/{f}") for f in ("compose.yaml", "compose.mtls.yaml", "compose.demo.yaml", "compose.demo-mtls.yaml")]
    assert order == sorted(order) and a[-1] == "up"
    assert "/r/deploy/compose.demo-mtls.yaml" not in compose_args("1", tmp_path) + compose_args("0", tmp_path, demo="1") + compose_args(None, tmp_path, demo="1")


def _tgt(v):  # the container path of "host:target[:ro]"; the host part may hold ${VAR:-default}
    return v.rsplit(":", 2)[1] if v.endswith((":ro", ":rw")) else v.rsplit(":", 1)[1]


def _merge(a, b):
    if isinstance(a, dict) and isinstance(b, dict):
        return {k: _merge(a[k], b[k]) if k in a and k in b else b[k] if k in b else a[k] for k in {**a, **b}}
    return b


def render(*files):
    out: dict = {}
    for f in files:
        for name, svc in services(f).items():
            cur = out.setdefault(name, {})
            vols = {_tgt(v): v for v in cur.get("volumes", [])}
            vols.update({_tgt(v): v for v in svc.get("volumes", [])})
            ports = [*cur.get("ports", []), *[p for p in svc.get("ports", []) if p not in cur.get("ports", [])]]
            merged = _merge(cur, {k: v for k, v in svc.items() if k not in ("volumes", "ports")})
            out[name] = {**merged, **({"volumes": list(vols.values())} if vols else {}), **({"ports": ports} if ports else {})}
    return out


FILES = (DEPLOY / "compose.yaml", OVERLAY, DEMO)
PLAIN_OK = {("customer", "CUSTOMER_ORIGIN"), ("console", "CONSOLE_SIM_ORIGIN")}


def check_demo_mtls(r):
    """Every assertion the combined render must keep; the mutants below break each one."""
    cs, cu = r["callstate"]["environment"], r["customer"]["environment"]
    assert cu["CUSTOMER_CALLSTATE_URL"] == "https://callstate:8800"
    ca = cu["SSL_CERT_FILE"]
    assert any(_tgt(v) == ca and v.endswith(":ro") and "/live/" in v and v.split(":ro")[0].endswith("/ca.crt") for v in r["customer"]["volumes"]), "CA mount"
    assert sorted(_tgt(v) for v in r["customer"]["volumes"]) == sorted(["/data/customer", ca, "/run/demo/customer_peer_token"]), "customer mounts"
    assert any(_tgt(v) == "/run/demo/customer_peer_token" and v.endswith(":ro") for v in r["customer"]["volumes"]), "peer token read-only"
    assert [v for v in r["customer"]["volumes"] if "/live/" in v and not v.endswith("/live/callstate-server/ca.crt:" + ca + ":ro")] == []
    assert r["agent"]["environment"].get("SYNAPSE_CHAT_VERIFY") == "1"
    assert (cs.get("SYNAPSE_CHAT_VERIFY"), cs.get("SYNAPSE_SIMULATOR"), cu.get("CUSTOMER_DEMO_PHONE")) == ("1", "1", "1")
    assert cs.get("OTP_SENDER") == "demo_phone"
    assert cs["DOB_PEPPER_FILE"] == "/run/demo/dob_pepper" and "../.secrets/demo/dob_pepper:/run/demo/dob_pepper:ro" in r["callstate"]["volumes"]
    vp = {_tgt(v): v for v in r["callstate"]["volumes"] if "voiceprint" in v}
    assert vp == {"/run/demo/voiceprint": "../.secrets/demo/voiceprint:/run/demo/voiceprint",
                  "/run/demo/voiceprint-key": "../.secrets/demo/voiceprint-key:/run/demo/voiceprint-key:ro"}
    assert cs["VOICEPRINT_KEY_FILE"] == "/run/demo/voiceprint-key/key"
    assert [n for n, d in r.items() if n != "callstate" and "/demo/voiceprint" in str(d)] == []
    origins = cs["CALL_ALLOWED_ORIGINS"].split(",")
    assert sorted(origins) == sorted(["https://127.0.0.1:8800", "https://localhost:8800", cu["CUSTOMER_ORIGIN"], r["console"]["environment"]["CONSOLE_SIM_ORIGIN"]])
    assert sorted(o for o in origins if o.startswith("http://")) == sorted([cu["CUSTOMER_ORIGIN"], r["console"]["environment"]["CONSOLE_SIM_ORIGIN"]])
    hosts = cs["CALL_ALLOWED_HOSTS"].split(",")
    assert sorted(hosts) == sorted(["127.0.0.1:8800", "localhost:8800", "[::1]:8800", "callstate:8803", "127.0.0.1:8803", "callstate", "callstate:8800"])
    for name, d in r.items():
        for var in ("TLS_SERVER_DIR", "TLS_CLIENT_DIR"):
            if var in d.get("environment", {}):
                target = d["environment"][var]
                assert any(_tgt(v) == target and v.endswith(":ro") and "/live/" in v for v in d["volumes"]), (name, var)
    for name in SERVERS:
        assert "synapse.tls.probe" in r[name]["healthcheck"]["test"], name
    assert any(_tgt(v) == r["tts"]["environment"]["TLS_CLIENT_DIR"] and v.endswith("/live/tts-client:/run/synapse/tls/client:ro") for v in r["tts"]["volumes"]), "tts probe client cert"
    for name, d in r.items():
        for p in d.get("ports", []):
            assert str(p).startswith("127.0.0.1:"), (name, p)
    for name, d in r.items():
        for k, v in d.get("environment", {}).items():
            assert not str(v).startswith(("http://", "ws://")) or (name, k) in PLAIN_OK, (name, k)


def test_demo_plus_mtls_with_the_fix_renders_correctly():
    check_demo_mtls(render(*FILES, DEMO_MTLS))


def test_the_mutants_are_red():
    """Revert the override: each of these must fail check_demo_mtls, or the test is not testing."""
    good = render(*FILES, DEMO_MTLS)
    with pytest.raises(AssertionError):
        check_demo_mtls(render(*FILES))
    bad = render(*FILES, DEMO_MTLS)
    bad["customer"]["environment"]["CUSTOMER_CALLSTATE_URL"] = "http://callstate:8800"
    with pytest.raises(AssertionError):
        check_demo_mtls(bad)
    bad = render(*FILES, DEMO_MTLS)
    bad["customer"]["volumes"] = [v for v in bad["customer"]["volumes"] if "/ca.crt" not in v]
    with pytest.raises(AssertionError):
        check_demo_mtls(bad)
    bad = render(*FILES, DEMO_MTLS)
    bad["callstate"]["environment"]["CALL_ALLOWED_ORIGINS"] += ",http://127.0.0.1:8800"
    with pytest.raises(AssertionError):
        check_demo_mtls(bad)
    bad = render(*FILES, DEMO_MTLS)
    bad["callstate"]["environment"]["CALL_ALLOWED_HOSTS"] = good["callstate"]["environment"]["CALL_ALLOWED_HOSTS"].replace(",callstate:8800", "")
    with pytest.raises(AssertionError):
        check_demo_mtls(bad)
    for extra in ("../.pki/live/callstate-server:/run/synapse/tls/server:ro", "../.pki/ca/ca.key:/run/synapse/ca.key:ro"):
        bad = render(*FILES, DEMO_MTLS)
        bad["customer"]["volumes"].append(extra)
        with pytest.raises(AssertionError):
            check_demo_mtls(bad)
    bad = render(*FILES, DEMO_MTLS)
    bad["tts"]["volumes"] = [v for v in bad["tts"]["volumes"] if "tts-client" not in v]
    with pytest.raises(AssertionError):
        check_demo_mtls(bad)
    for host in ("*", "evil.example:8800"):
        bad = render(*FILES, DEMO_MTLS)
        bad["callstate"]["environment"]["CALL_ALLOWED_HOSTS"] += "," + host
        with pytest.raises(AssertionError):
            check_demo_mtls(bad)
    for svc, var in (("callstate", "SYNAPSE_CHAT_VERIFY"), ("callstate", "SYNAPSE_SIMULATOR"), ("customer", "CUSTOMER_DEMO_PHONE"),
                     ("callstate", "OTP_SENDER")):
        bad = render(*FILES, DEMO_MTLS)
        bad[svc]["environment"][var] = "0"
        with pytest.raises(AssertionError):
            check_demo_mtls(bad)
    bad = render(*FILES, DEMO_MTLS)
    bad["customer"]["ports"] = ["0.0.0.0:8901:8901/tcp"]
    with pytest.raises(AssertionError):
        check_demo_mtls(bad)
    bad = render(*FILES, DEMO_MTLS)
    bad["memory"]["volumes"] = [v for v in bad["memory"]["volumes"] if "memory-client" not in v]
    with pytest.raises(AssertionError):
        check_demo_mtls(bad)


def test_demo_mtls_overlay_is_minimal():
    text = DEMO_MTLS.read_text()
    assert "!reset" not in text and "!override" not in text and "ports:" not in text.replace("no published port", "")
    s = services(DEMO_MTLS)
    assert set(s) == {"callstate", "customer", "console"}
    assert set(s["console"]) == {"environment"} and set(s["console"]["environment"]) == {"CONSOLE_SIM_URL", "CONSOLE_SIM_ORIGIN", "CONSOLE_SIM_CUSTOMERS"}
    assert set(s["callstate"]) == {"environment"} and set(s["callstate"]["environment"]) == {"CALL_ALLOWED_ORIGINS", "CALL_ALLOWED_HOSTS"}
    assert set(s["customer"]) == {"environment", "volumes"} and set(s["customer"]["environment"]) == {"CUSTOMER_CALLSTATE_URL", "SSL_CERT_FILE", "LIVEKIT_WS_URL"}


def test_mtls_langfuse_redis_keeps_the_maxmemory():
    import yaml
    from pathlib import Path
    doc = yaml.safe_load((Path(__file__).resolve().parents[1] / "deploy" / "compose.mtls.yaml").read_text())
    assert "--maxmemory 144mb" in " ".join(doc["services"]["langfuse-redis"]["command"])


def test_langfuse_tls_accepts_knowledge_and_mcp_and_not_studio():
    """Every service that exports spans presents its own client certificate to langfuse-tls, which lists it by identity name."""
    cmd = services(OVERLAY)["langfuse-tls"]["command"]
    clients = cmd[cmd.index("--listen-mtls") + 1].rsplit(":", 1)[1].split(",")
    assert {"mcp", "knowledge"} <= set(clients) and "studio" not in clients
    base, mcp_apps = services(DEPLOY / "compose.yaml"), services(DEPLOY / "compose.mcp-apps.yaml")
    for name, doc in (("knowledge", services(OVERLAY)), ("mcp", mcp_apps)):
        env = doc[name]["environment"]
        assert env["LANGFUSE_HOST"] == "${STACK_LANGFUSE_HOST-https://langfuse-web:3443}", name  # the mTLS listener, never the plain one
        assert any(v.endswith(f"/live/{name}-client:/run/synapse/tls/client:ro") for v in doc[name]["volumes"]), name
    for name, doc in (("knowledge", base), ("mcp", mcp_apps)):
        assert "langfuse_secret_key" in doc[name]["secrets"], name
        env = doc[name]["environment"]
        assert env["LANGFUSE_SECRET_KEY_FILE"] == "/run/secrets/langfuse_secret_key" and "LANGFUSE_PUBLIC_KEY" in env, name
    assert "LANGFUSE_HOST" not in base["studio"]["environment"] and "langfuse_secret_key" not in base["studio"]["secrets"]  # studio tracing is Task 6b's
