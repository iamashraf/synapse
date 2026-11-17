"""mTLS between services in compose: an overlay behind STACK_MTLS=1, off by default. Parses and runs scripts only; starts nothing."""
import hashlib
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
OVERLAY = DEPLOY / "compose.mtls.yaml"
PROOF = DEPLOY / "compose.mtls-proof.yaml"
STACK = ROOT / "scripts" / "stack.sh"


def services(path):
    return yaml.safe_load(path.read_text())["services"]


def compose_args(flag: str | None, tmp_path) -> list[str]:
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
    out = subprocess.run(["bash", "-c", f"ROOT=/r ENV_FILE=/r/.env\n{body}\ncompose up"], env=env, capture_output=True, text=True, check=True)
    return out.stdout.split()


# flag off: nothing changes

@pytest.mark.parametrize("flag", [None, "0", ""])
def test_flag_off_compose_call_is_exactly_the_base_file(flag, tmp_path):
    assert compose_args(flag, tmp_path) == ["compose", "--env-file", "/r/.env", "-f", "/r/deploy/compose.yaml", "up"]


def test_flag_on_layers_the_overlay_after_the_base(tmp_path):
    a = compose_args("1", tmp_path)
    assert a.index("/r/deploy/compose.yaml") < a.index("/r/deploy/compose.mtls.yaml") and a[-1] == "up"


# The default files are pinned by content, not by commit: the base moves on purpose (studio service, turn-taking defaults) and a commit pin
# rots at the first such change. A deliberate change to either file means re-pinning: run
#   shasum -a 256 deploy/compose.yaml deploy/livekit.yaml
# and paste the two digests below. An edit without re-pinning fails the test, which is the point: the mTLS wiring lives in the overlay.
PINNED = {
    "deploy/compose.yaml": "2c1b5870ed26a82a141a20fd1e7968cb20b3934e650392c979af526c820391bc",
    "deploy/livekit.yaml": "6c155889746020d40bb270984c247a9432ee0ad60d6cedb5ef44060cbccc129f",
}


@pytest.mark.parametrize("path", PINNED)
def test_base_files_match_their_pinned_digest(path):
    got = hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
    assert got == PINNED[path], f"{path} changed: if on purpose, re-pin with shasum -a 256 {path}; the mTLS wiring must live in the overlay"


def test_overlay_only_adds_or_overrides_and_removes_no_base_service():
    text = OVERLAY.read_text()
    assert "!reset" not in text and "!override" not in text  # the only ways an overlay drops base keys or services
    base, over = services(DEPLOY / "compose.yaml"), services(OVERLAY)
    assert set(over) - set(base) <= {"livekit-tls", "langfuse-tls"}  # a service the overlay adds is named here on purpose


def test_stack_sh_mtls_steps_are_all_behind_the_flag():
    text = STACK.read_text()
    for line in text.splitlines():
        if "mtls_prepare" in line and "mtls_prepare()" not in line:
            assert line.strip().startswith('[ "${STACK_MTLS:-0}" = 1 ] &&'), line
    assert text.count('"${STACK_MTLS:-0}" = 1') >= 4  # services list, compose layer, prepare, ready


# the flag is strict: only unset, 0 or 1 (same rule as synapse/tls/switch.py); anything else stops before any container starts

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
    r = run_stack(flag, tmp_path, "nosuchcommand")  # reaches usage (64), which starts nothing
    assert r.returncode == 64 and "STACK_MTLS" not in r.stderr.replace("STACK_MTLS=1 layers", "")


# overlay content

SERVERS = ("callstate", "memory", "knowledge", "tts")
OWNER = {"livekit-tls": "livekit", "langfuse-web": "langfuse", "langfuse-worker": "langfuse", "langfuse-tls": "langfuse", "console": "console"}
EXTRA_OWNER = {"console": "staff-gateway"}  # a second certificate identity: the studio trusts X-Synapse-Staff only from staff-gateway


def test_overlay_gives_each_server_its_own_folders_read_only():
    s = services(OVERLAY)
    for name in SERVERS:
        vols = s[name]["volumes"]
        assert any(v.endswith(f"/live/{name}-server:/run/synapse/tls/server:ro") for v in vols), name
        assert any(v.endswith(f"/live/{name}-client:/run/synapse/tls/client:ro") for v in vols) == (name != "tts"), name  # tts calls no service
        assert s[name]["environment"]["TLS_SERVER_DIR"] == "/run/synapse/tls/server"
    for name, d in s.items():
        for v in d.get("volumes", []):
            if "/live/" in v:
                assert v.endswith(":ro") and (f"/live/{OWNER.get(name, name)}-" in v or f"/live/{EXTRA_OWNER.get(name)}-" in v), (name, v)


def test_every_wired_client_has_a_client_folder_and_an_https_callstate_url():
    s = services(OVERLAY)
    for name in ("memory", "knowledge", "console", "agent", "observer"):
        env = s[name]["environment"]
        assert env["TLS_CLIENT_DIR"]
        assert env["CONSOLE_CALLSTATE_URL" if name == "console" else "CALLSTATE_URL"] == "https://callstate:8803"
    for name, d in s.items():
        for k, v in d.get("environment", {}).items():
            assert not str(v).startswith(("http://", "ws://")), (name, k)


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
    assert set(services(OVERLAY)) - set(services(DEPLOY / "compose.yaml")) == {"livekit-tls", "langfuse-tls"}


def test_no_key_material_in_the_overlay():
    text = OVERLAY.read_text()
    assert "PRIVATE KEY" not in text
    assert all(text[max(0, m.start() - 30):m.start()].endswith("/run/synapse/tls/server/") or text[max(0, m.start() - 30):m.start()].endswith("/run/synapse/tls/client/")
               for m in re.finditer("tls[.]key", text)), "tls.key only as a path inside a mounted folder"


# the live proof's compose must carry the overlay's wiring, so the proof stays tied to the real thing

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


# the page is http on the base stack (ws) and https under mTLS (wss): the wrong scheme is a mixed-content block
@pytest.mark.parametrize("path,scheme", [(DEPLOY / "compose.yaml", "ws"), (OVERLAY, "wss"), (PROOF, "wss")])
def test_livekit_ws_url_matches_the_customer_csp_and_scheme(path, scheme):
    """The browser gets LIVEKIT_WS_URL from call-state; the customer page CSP must allow that exact host:port in connect-src."""
    from synapse.customer.app import _STRICT
    csp = re.search(r"connect-src ([^;]*)", _STRICT).group(1).split()
    url = services(path)["callstate"]["environment"]["LIVEKIT_WS_URL"]
    assert url.split("://")[0] == scheme
    assert _hostport(url) in [_hostport(x) for x in csp if "://" in x]
