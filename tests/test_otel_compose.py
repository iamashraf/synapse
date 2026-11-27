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


def test_every_held_image_runs_only_behind_the_otel_profile():
    """verify_manifest.HELD may stay unapproved only because its services are provably off for `stack.sh up`: every service
    of a held image carries exactly profiles [otel], and no other service carries the otel profile."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("vm", DEPLOY.parent / "scripts" / "verify_manifest.py")
    vm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vm)
    entries = tomllib.loads((DEPLOY / "manifest.toml").read_text())["image"]
    held_refs = {e["ref"] for e in entries if ("image", e["name"]) in vm.HELD}
    assert len(held_refs) == len(vm.HELD) == 2
    held_services = {n for n, d in S.items() if d.get("image") in held_refs}
    assert held_services == set(NEW)
    assert all(S[n]["profiles"] == ["otel"] for n in held_services)
    assert {n for n, d in S.items() if "otel" in (d.get("profiles") or [])} == held_services
    assert all("@sha256:" in S[n]["image"] for n in held_services)
    assert all(e["approved"] is False for e in entries if e["ref"] in held_refs)  # the owner's flag: never set here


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


def test_telemetry_is_off_by_default_and_only_the_otel_overlay_turns_it_on():
    """No OTEL_ setting in any default file: without `stack.sh otel` no service exports, so no export errors and no
    flush wait at a job's end. compose.otel.yaml sets the collector's address and the compose name, nothing else."""
    for f in DEPLOY.glob("compose*.yaml"):
        if f.name != "compose.otel.yaml":
            assert "OTEL_" not in f.read_text(), f.name
    over = yaml.safe_load((DEPLOY / "compose.otel.yaml").read_text())["services"]
    assert set(over) == {"callstate", "console", "memory", "knowledge", "agent", "studio", "observer"} and set(over) <= set(S)
    for name, d in over.items():
        assert set(d) == {"environment"}, name
        assert d["environment"] == {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://otel-collector:4318", "OTEL_SERVICE_NAME": name}
