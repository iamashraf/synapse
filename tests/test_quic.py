"""The QUIC caller overlay (STACK_QUIC=1, docs/ref-quic-mode.md) and its pinned WebTransport certificate. Parses and runs scripts only; starts nothing."""
import hashlib
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from scripts import wt_cert

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
STACK = ROOT / "scripts" / "stack.sh"
NOW = datetime(2026, 12, 9, tzinfo=timezone.utc)


def stack_fn(name: str) -> str:
    return re.search(rf"^{name}\(\) \{{.*?^\}}", STACK.read_text(), re.S | re.M).group(0)


def test_quic_livekit_config_is_the_mtls_one_plus_a_webtransport_listener():
    quic = yaml.safe_load((DEPLOY / "livekit.quic.yaml").read_text())
    wt = quic.pop("webtransport")
    assert quic == yaml.safe_load((DEPLOY / "livekit.mtls.yaml").read_text())
    assert wt["bind_addresses"] == ["0.0.0.0"] and quic["bind_addresses"] == ["127.0.0.1"]  # only QUIC leaves loopback
    assert wt["tls_cert_file"].startswith("/run/synapse/webtransport/") and wt["tls_key_file"].startswith("/run/synapse/webtransport/")
    assert set(wt["allowed_origins"]) == {"https://127.0.0.1:8800", "https://localhost:8800"}


def test_overlay_publishes_the_listener_and_points_the_call_page_at_it():
    s = yaml.safe_load((DEPLOY / "compose.quic.yaml").read_text())["services"]
    assert set(s) == {"livekit", "callstate", "console"}
    port = yaml.safe_load((DEPLOY / "livekit.quic.yaml").read_text())["webtransport"]["port"]
    assert s["livekit"]["ports"] == [f"127.0.0.1:{port}:{port}/udp"]
    assert "./livekit.quic.yaml:/etc/livekit.yaml:ro" in s["livekit"]["volumes"]
    assert s["livekit"]["image"] == "localhost/synapse-livekit:latest"  # the fork build, only in QUIC mode
    assert "${SDK_DIST:-../vendor/client-sdk-js/dist}:/sdk:ro" in s["callstate"]["volumes"]  # the forked SDK over the image's stock one
    env = s["callstate"]["environment"]
    assert env["CALLER_TRANSPORT"] == "moq" and env["LIVEKIT_WT_PORT"] == str(port)
    assert env["LIVEKIT_WT_CERT_HASH"] == "${LIVEKIT_WT_CERT_HASH:-}" and ":-wss://127.0.0.1:" in env["LIVEKIT_WS_URL"]


def test_quic_call_state_console_and_customer_csp_share_one_url():
    s = yaml.safe_load((DEPLOY / "compose.quic.yaml").read_text())["services"]
    urls = {s[n]["environment"]["LIVEKIT_WS_URL"] for n in ("callstate", "console")}
    assert len(urls) == 1
    default = re.fullmatch(r"\$\{CALLER_LIVEKIT_WS_URL:-(.+)\}", urls.pop()).group(1)
    assert f"CALLER_LIVEKIT_WS_URL={default}" in STACK.read_text()
    cust = yaml.safe_load((DEPLOY / "compose.demo-mtls.yaml").read_text())["services"]["customer"]["environment"]["LIVEKIT_WS_URL"]
    assert cust == "${CALLER_LIVEKIT_WS_URL:-wss://call.localhost:9980}"


def test_each_page_csp_allows_exactly_the_url_call_state_hands_out():
    from synapse.console import app as console
    from synapse.customer import app as customer
    for url in ("wss://127.0.0.1:9980", "wss://call.localhost:9980"):  # QUIC on, QUIC off
        csp = console.csp_for(console.livekit_ws({"LIVEKIT_WS_URL": url}))
        assert f"connect-src 'self' {url};" in csp
    assert console.livekit_ws({"LIVEKIT_WS_URL": "wss://*"}) == console.DEFAULT_LIVEKIT_WS
    assert " wss:;" not in console.CSP and " wss: " not in customer.csp_for(None)


def compose_run(tmp_path, *args, **flags):
    """stack.sh's compose() with a fake podman (prints its args and the exported hash) and a fake python (prints a hash)."""
    (tmp_path / ".venv/bin").mkdir(parents=True)
    py = tmp_path / ".venv/bin/python"
    py.write_text('#!/bin/sh\necho "ab12${3-}"\n')  # $3 is --renew when given
    fake = tmp_path / "podman"
    fake.write_text('#!/bin/sh\necho "hash=${LIVEKIT_WT_CERT_HASH-unset}"; for a in "$@"; do echo "$a"; done\n')
    for f in (py, fake):
        f.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("STACK_")} | {"PATH": f"{tmp_path}:{os.environ['PATH']}", **flags}
    out = subprocess.run(["sh", "-c", f"set -eu\nROOT={tmp_path} ENV_FILE=/r/.env\n{stack_fn('compose')}\ncompose up {' '.join(args)}"],
                         env=env, capture_output=True, text=True, check=True)
    return out.stdout.split()


def test_compose_layers_quic_last_with_the_pinned_hash_and_only_under_mtls(tmp_path):
    a = compose_run(tmp_path / "on", STACK_MTLS="1", STACK_DEMO="1", STACK_QUIC="1")
    files = [x.rsplit("/", 1)[-1] for x in a if x.endswith(".yaml")]
    assert files[-1] == "compose.quic.yaml" and files.index("compose.mtls.yaml") < files.index("compose.demo-mtls.yaml") < len(files) - 1
    assert a[0] == "hash=ab12"  # read only: a plain up, status or logs never replaces the certificate
    assert compose_run(tmp_path / "one", "-d --no-deps --force-recreate callstate", STACK_MTLS="1", STACK_QUIC="1")[0] == "hash=ab12"
    both = compose_run(tmp_path / "both", "-d --no-deps --force-recreate livekit livekit-tls callstate", STACK_MTLS="1", STACK_QUIC="1")
    assert both[0] == "hash=ab12--renew"  # only a recreate of both may renew
    off = compose_run(tmp_path / "off", STACK_QUIC="1")  # remember_choices refuses this before compose; compose alone ignores it
    assert off[0] == "hash=unset" and not [x for x in off if x.endswith("compose.quic.yaml")]


def remember(tmp_path, cmd, **env):
    base = {k: v for k, v in os.environ.items() if k not in ("STACK_MCP", "STUDIO_USE_ANT_LOGIN", "STACK_MTLS", "STACK_DEMO", "STACK_QUIC")}
    body = f"set -eu\nOUT={tmp_path}\n{stack_fn('remember_choices')}\nremember_choices {cmd}\necho \"${{STACK_QUIC-unset}}\""
    return subprocess.run(["sh", "-c", body], env={**base, **env}, capture_output=True, text=True)


def test_stack_quic_is_off_by_default_and_opt_in(tmp_path):
    assert remember(tmp_path, "up", STACK_MTLS="1").stdout == "unset\n"  # stock LiveKit over WebRTC, also under mTLS
    assert remember(tmp_path, "up", STACK_MTLS="0").stdout == "unset\n"
    assert not (tmp_path / "choice.STACK_QUIC").exists()  # a default is not a remembered choice
    assert remember(tmp_path, "up", STACK_MTLS="1", STACK_QUIC="1").stdout == "1\n" and remember(tmp_path, "up", STACK_MTLS="1").stdout == "1\n"
    assert remember(tmp_path, "up", STACK_MTLS="1", STACK_QUIC="0").stdout == "0\n" and remember(tmp_path, "up", STACK_MTLS="1").stdout == "0\n"


def test_default_stack_runs_stock_livekit_and_the_baked_stock_sdk():
    base = yaml.safe_load((DEPLOY / "compose.yaml").read_text())["services"]
    assert base["livekit"]["image"].startswith("docker.io/livekit/livekit-server@sha256:")
    assert base["callstate"]["environment"]["SDK_DIST"] == "/sdk" and not [v for v in base["callstate"]["volumes"] if "vendor" in v]
    assert "COPY --from=web /web/node_modules/livekit-client/dist /sdk" in (DEPLOY / "synapse.Dockerfile").read_text()
    text = STACK.read_text()  # up asks for the fork image and SDK only in QUIC mode
    assert 'for img in synapse-app synapse-tts $([ "${STACK_QUIC:-0}" = 1 ] && echo synapse-livekit); do' in text
    assert '[ "${STACK_QUIC:-0}" != 1 ] || [ -f "${SDK_DIST:-$ROOT/vendor/client-sdk-js/dist}/livekit-client.esm.mjs" ]' in text


def test_stack_quic_is_strict_remembered_and_needs_mtls(tmp_path):
    assert remember(tmp_path, "up", STACK_QUIC="true").returncode == 1  # never silently WebRTC
    alone = remember(tmp_path, "up", STACK_QUIC="1")
    assert alone.returncode == 1 and "STACK_MTLS=1" in alone.stderr
    assert remember(tmp_path, "up", STACK_QUIC="1", STACK_MTLS="1").stdout == "1\n"
    assert remember(tmp_path, "up", STACK_MTLS="1").stdout == "1\n"  # a recreate from a bare shell keeps QUIC
    assert remember(tmp_path, "up", STACK_QUIC="0").stdout == "0\n" and remember(tmp_path, "up").stdout == "0\n"  # switching back is STACK_QUIC=0


def cert_line(tmp_path, days=None, **flags):
    """stack.sh's quic_cert_line with a fake python that answers --days (exit 1 when days is None)."""
    (tmp_path / ".venv/bin").mkdir(parents=True)
    py = tmp_path / ".venv/bin/python"
    py.write_text(f"#!/bin/sh\n{'exit 1' if days is None else f'echo {days}'}\n")
    py.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("STACK_")} | flags
    body = f"set -eu\nROOT={tmp_path}\n{stack_fn('quic_cert_line')}\nquic_cert_line"
    return subprocess.run(["sh", "-c", body], env=env, capture_output=True, text=True, check=True).stdout


def test_status_reports_the_certificate_expiry_and_warns_inside_the_window(tmp_path):
    on = {"STACK_MTLS": "1", "STACK_QUIC": "1"}
    assert cert_line(tmp_path / "a", 9, **on) == "quic cert   9 days left\n"
    for n, d in enumerate((2, 0)):
        line = cert_line(tmp_path / f"w{n}", d, **on)
        assert line.startswith("quic cert   WARN") and "recreate livekit callstate" in line
    assert cert_line(tmp_path / "e", -1, **on).startswith("quic cert   EXPIRED")
    assert cert_line(tmp_path / "m", None, **on).startswith("quic cert   MISSING")
    assert cert_line(tmp_path / "off", 1, STACK_MTLS="1", STACK_QUIC="0") == ""  # the WebRTC fallback says nothing


def test_wt_cert_days_prints_the_days_left_and_writes_nothing(tmp_path):
    script = [sys.executable, str(ROOT / "scripts/wt_cert.py")]
    assert subprocess.run([*script, str(tmp_path), "--days"], capture_output=True).returncode == 1 and not list(tmp_path.iterdir())
    wt_cert.ensure(tmp_path, datetime.now(timezone.utc))
    assert subprocess.run([*script, str(tmp_path), "--days"], capture_output=True, text=True).stdout.strip() == "12"  # 13 days minus the seconds since issue


def test_wt_cert_is_a_pinnable_p256_cert_and_is_kept_until_due(tmp_path):
    h = wt_cert.ensure(tmp_path, NOW)
    cert = x509.load_pem_x509_certificate((tmp_path / "tls.crt").read_bytes())
    assert h == hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
    assert isinstance(cert.public_key(), ec.EllipticCurvePublicKey) and cert.public_key().curve.name == "secp256r1"
    assert cert.not_valid_after_utc - cert.not_valid_before_utc <= timedelta(days=14)  # Chrome's serverCertificateHashes limit
    assert (tmp_path / "tls.key").stat().st_mode & 0o077 == 0
    assert wt_cert.ensure(tmp_path, NOW + timedelta(days=9), renew=True) == h  # still 4 days left: kept
    assert wt_cert.ensure(tmp_path, NOW + timedelta(days=11)) == h  # due, but only --renew replaces it
    assert wt_cert.ensure(tmp_path, NOW + timedelta(days=11), renew=True) != h  # 2 days left: a new pair


def test_wt_cert_replaces_an_unreadable_certificate(tmp_path):
    (tmp_path / "tls.crt").write_text("not a cert")
    assert re.fullmatch(r"[0-9a-f]{64}", wt_cert.ensure(tmp_path, NOW))


def test_model_profile_is_remembered_like_the_overlays(tmp_path):
    def profile(cmd, **env):
        return subprocess.run(["sh", "-c", f"set -eu\nOUT={tmp_path}\n{stack_fn('remember_choices')}\nremember_choices {cmd}\necho \"${{SYNAPSE_MODEL_PROFILE-unset}}\""],
                              env={k: v for k, v in os.environ.items() if k not in ("SYNAPSE_MODEL_PROFILE", "STACK_QUIC")} | env, capture_output=True, text=True).stdout
    assert profile("up") == "unset\n"
    assert profile("up", SYNAPSE_MODEL_PROFILE="local") == "local\n"
    assert profile("recreate agent") == "local\n"  # a recreate from a bare shell keeps the local profile
    assert profile("up", SYNAPSE_MODEL_PROFILE="cloud") == "cloud\n" and profile("recreate agent") == "cloud\n"  # switching back is explicit


def test_wt_cert_replaces_a_pair_livekit_could_not_serve(tmp_path):
    h = wt_cert.ensure(tmp_path, NOW)
    assert wt_cert.ensure(tmp_path, NOW + timedelta(days=14)) != h  # expired: replaced without --renew
    h = wt_cert.ensure(tmp_path, NOW)
    (tmp_path / "tls.key").unlink()
    assert wt_cert.ensure(tmp_path, NOW) != h  # key missing
    h = wt_cert.ensure(tmp_path, NOW)
    other = ec.generate_private_key(ec.SECP256R1())  # a crash between the two writes: new key, old cert
    (tmp_path / "tls.key").write_bytes(other.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    assert wt_cert.ensure(tmp_path, NOW) != h
