"""Demo-1 console wiring: compose service, host-built web app, data volume, shared staff token."""
import os
import re
import stat
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "deploy" / "compose.yaml"
STACK = ROOT / "scripts" / "stack.sh"
SECRET_ENV = "STAFF_TOKEN_FILE"  # the one name of the shared-secret file setting; rename here and in compose.yaml / stack.sh


def svc(name):
    return yaml.safe_load(COMPOSE.read_text())["services"][name]


def test_console_is_published_on_loopback_only_and_on_offline_only():
    d = svc("console")
    assert d["ports"] == ["127.0.0.1:8900:8900/tcp"]
    assert d["networks"] == ["offline"]  # callstate's network; never egress
    assert d["command"] == ["python", "-m", "synapse.console", "serve", "--port", "8900"]
    assert d["image"] == svc("callstate")["image"]


def test_console_is_hardened_like_the_other_services():
    d = svc("console")
    assert d["read_only"] is True and d["cap_drop"] == ["ALL"] and "/tmp" in d["tmpfs"]
    assert "no-new-privileges" in d["security_opt"] and d["restart"] == "unless-stopped"
    assert not d.get("privileged") and d.get("network_mode") is None and "user" not in d  # the image's USER is the non-root app
    assert "USER app" in (ROOT / "deploy" / "synapse.Dockerfile").read_text()
    assert not [v for v in d["volumes"] if "sock" in str(v)]
    assert "/api/health" in " ".join(d["healthcheck"]["test"])


def test_console_env_and_flows_mounts():
    d = svc("console")
    e = d["environment"]
    assert e["CONSOLE_CALLSTATE_URL"] == "http://callstate:8800"
    assert e["CONSOLE_DATA_DIR"] == "/data/console" and e["CONSOLE_WEB_DIR"] == "/app/web"
    assert e["CONSOLE_INSECURE_LOOPBACK_COOKIES"] == "1"
    assert "../flows:/app/flows" in d["volumes"]  # rw: the console is the only writer
    assert "../flows:/app/flows:ro" in svc("callstate")["volumes"]
    assert "../prompts:/app/prompts:ro" in d["volumes"]
    assert d["depends_on"]["callstate"] == {"condition": "service_healthy"}


def test_no_node_image_in_compose():
    text = COMPOSE.read_text().lower()
    assert not re.search(r"image:.*\bnode\b", text) and not re.search(r"image:.*\bnpm\b", text)


