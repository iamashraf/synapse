"""The collector and Jaeger in deploy/compose.yaml (ADR 0130): offline, small, pinned, and nothing waits for them."""
import tomllib
from pathlib import Path

import yaml

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
BASE = yaml.safe_load((DEPLOY / "compose.yaml").read_text())
S = BASE["services"]
NEW = ("otel-collector", "jaeger")


def test_offline_only_so_no_egress():
    for n in NEW:
        assert S[n]["networks"] == ["offline"], n
    assert BASE["networks"]["offline"] == {"internal": True}


def test_small_and_hardened():
    for n in NEW:
        assert float(S[n]["cpus"]) <= 0.25 and S[n]["mem_limit"] in ("256m", "384m"), n
        assert S[n]["read_only"] and S[n]["cap_drop"] == ["ALL"] and S[n]["pull_policy"] == "never", n
        assert S[n]["environment"]["GOMEMLIMIT"].endswith("MiB"), n


def test_digest_pinned_and_held_for_the_owner_behind_their_own_profile():
    """The owner approves an image (deploy/manifest.toml); until then only `stack.sh otel` refuses, `up` is not blocked."""
    entries = {i["ref"]: i for i in tomllib.loads((DEPLOY / "manifest.toml").read_text())["image"]}
    for n in NEW:
        e = entries[S[n]["image"]]
        assert "@sha256:" in S[n]["image"] and e["profile"] == "otel" and S[n]["profiles"] == ["otel"], n
        assert e["approved"] is False, n  # the owner's flag: never set here


def test_stack_sh_otel_checks_approval_before_starting_and_up_never_starts_them():
    text = (DEPLOY.parent / "scripts" / "stack.sh").read_text()
    body = text[text.index("\notel() {"):text.index("\n}", text.index("\notel() {"))]
    assert body.index("verify_manifest.py\" approved --profile otel ||") < body.index("compose --profile otel up")
    up = text[text.index("\nup() {"):text.index("\n}", text.index("\nup() {"))]
    assert "--profile otel" not in up and "otel-collector" not in up


def test_only_the_scrape_endpoint_and_the_jaeger_ui_are_published_on_loopback():
    assert S["otel-collector"]["ports"] == ["127.0.0.1:8889:8889/tcp"]
    assert S["jaeger"]["ports"] == ["127.0.0.1:16687:16686/tcp"]


def test_config_mounted_read_only_and_the_receivers_are_the_ones_compose_names():
    assert "./otel/collector.yaml:/etc/otelcol/config.yaml:ro" in S["otel-collector"]["volumes"]
    assert "./otel/jaeger.yaml:/etc/jaeger/config.yaml:ro" in S["jaeger"]["volumes"]
    cfg = yaml.safe_load((DEPLOY / "otel" / "collector.yaml").read_text())
    assert cfg["receivers"]["otlp"]["protocols"] == {"http": {"endpoint": "0.0.0.0:4318"}}  # no gRPC listener
    assert cfg["exporters"]["otlp_grpc/jaeger"]["endpoint"] == "jaeger:4317"
    assert cfg["exporters"]["prometheus"]["endpoint"] == "0.0.0.0:8889"
    for p in cfg["service"]["pipelines"].values():
        assert p["processors"][0] == "memory_limiter", p


def test_no_service_waits_for_the_collector_and_it_holds_no_secret():
    assert not any("otel-collector" in (s.get("depends_on") or {}) for s in S.values())
    for n in NEW:
        assert "secrets" not in S[n], n
