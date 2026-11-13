"""deploy/livekit.yaml must hand clients only loopback STUN servers.

Without rtc.stun_servers (or with an empty list) LiveKit gives every client Google's public STUN server.
"""
import ipaddress
from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parent.parent / "deploy" / "livekit.yaml"


def _host(server: str) -> str:
    # "127.0.0.1:9982", "[::1]:9982", "stun:127.0.0.1:9982"
    server = server.removeprefix("stun:")
    if server.startswith("["):
        return server[1:server.index("]")]
    return server.rsplit(":", 1)[0] if server.count(":") == 1 else server


def stun_problems(config: dict) -> list[str]:
    servers = (config.get("rtc") or {}).get("stun_servers")
    if not servers:
        return ["rtc.stun_servers is missing or empty, so LiveKit falls back to public STUN"]
    problems = []
    for s in servers:
        try:
            loopback = ipaddress.ip_address(_host(str(s))).is_loopback
        except ValueError:
            loopback = False  # a hostname, even "localhost", is not accepted
        if not loopback:
            problems.append(f"not a loopback address: {s}")
    return problems


def test_livekit_config_lists_only_loopback_stun() -> None:
    assert stun_problems(yaml.safe_load(CONFIG.read_text())) == []


def test_stun_check_rejects_unsafe_configs() -> None:
    assert stun_problems({"rtc": {}})
    assert stun_problems({})
    assert stun_problems({"rtc": {"stun_servers": []}})
    assert stun_problems({"rtc": {"stun_servers": ["stun.l.google.com:19302"]}})
    assert stun_problems({"rtc": {"stun_servers": ["127.0.0.1:9982", "74.125.250.129:19302"]}})
    assert stun_problems({"rtc": {"stun_servers": ["localhost:9982"]}})
    assert stun_problems({"rtc": {"stun_servers": ["[::1]:9982"]}}) == []
