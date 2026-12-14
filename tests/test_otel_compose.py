"""The collector, Prometheus and Grafana in deploy/compose.yaml: offline, small, pinned, and nothing waits for the collector."""
import tomllib
from pathlib import Path

import yaml

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
BASE = yaml.safe_load((DEPLOY / "compose.yaml").read_text())
S = BASE["services"]
NEW = ("otel-collector", "prometheus", "grafana")


def test_no_egress_and_the_metrics_network_is_narrow():
    """Only the collector joins offline (apps send it spans there); Prometheus and Grafana sit on the internal metrics network."""
    assert S["otel-collector"]["networks"] == ["offline", "metrics"]
    for n in ("prometheus", "grafana"):
        assert S[n]["networks"] == ["metrics"], n
    assert BASE["networks"]["offline"] == {"internal": True} and BASE["networks"]["metrics"] == {"internal": True}
    assert sorted(n for n, d in S.items() if "metrics" in d.get("networks", [])) == sorted(NEW)


def test_small_and_hardened():
    for n in NEW:
        assert float(S[n]["cpus"]) <= 0.25 and S[n]["mem_limit"] in ("256m", "384m"), n
        assert S[n]["read_only"] and S[n]["cap_drop"] == ["ALL"] and S[n]["pull_policy"] == "never", n
        assert S[n]["environment"]["GOMEMLIMIT"].endswith("MiB"), n
        assert S[n]["security_opt"] == ["no-new-privileges"] and S[n]["tmpfs"] == ["/tmp"], n
        assert S[n]["healthcheck"] if n != "otel-collector" else "healthcheck" not in S[n], n  # the collector image is distroless


def test_every_held_image_runs_only_behind_the_otel_profile():
    """verify_manifest.HELD may stay unapproved only because its services are provably off for `stack.sh up`: every service
    of a held image carries exactly profiles [otel], and no other service carries the otel profile."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("vm", DEPLOY.parent / "scripts" / "verify_manifest.py")
    vm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vm)
    entries = tomllib.loads((DEPLOY / "manifest.toml").read_text())["image"]
    held_refs = {e["ref"] for e in entries if ("image", e["name"]) in vm.HELD}
    assert len(held_refs) == len(vm.HELD) == 3
    held_services = {n for n, d in S.items() if d.get("image") in held_refs}
    assert held_services == set(NEW)
    assert all(S[n]["profiles"] == ["otel"] for n in held_services)
    assert {n for n, d in S.items() if "otel" in (d.get("profiles") or [])} == held_services
    assert all("@sha256:" in S[n]["image"] for n in held_services)
    assert all(e["approved"] is False for e in entries if e["ref"] in held_refs)


def test_only_grafana_is_published_on_loopback():
    assert "ports" not in S["otel-collector"]  # Prometheus scrapes it over the internal networks; Grafana is the one way in
    assert S["grafana"]["ports"] == ["127.0.0.1:3301:3000/tcp"]
    assert "ports" not in S["prometheus"]
    assert "jaeger" not in S and not (DEPLOY / "otel" / "jaeger.yaml").exists()


def test_grafana_and_prometheus_only_behind_the_otel_profile():
    for n in ("prometheus", "grafana"):
        assert S[n]["profiles"] == ["otel"] and S[n]["networks"] == ["metrics"], n
    assert S["grafana"]["depends_on"] == {"prometheus": {"condition": "service_healthy"}}
    assert {"prometheus_data", "grafana_data"} <= set(BASE["volumes"])


def test_grafana_password_is_a_secret_file_not_env():
    env = S["grafana"]["environment"]
    assert "GF_SECURITY_ADMIN_PASSWORD" not in env
    assert env["GF_SECURITY_ADMIN_PASSWORD__FILE"] == "/run/secrets/grafana_admin_password"
    assert S["grafana"]["secrets"] == ["grafana_admin_password"]
    assert BASE["secrets"]["grafana_admin_password"] == {"file": "${SECRETS_DIR:-../.secrets}/grafana/admin_password"}
    assert env["GF_AUTH_ANONYMOUS_ENABLED"] == "false" and env["GF_USERS_ALLOW_SIGN_UP"] == "false"


def test_grafana_phones_nobody_and_logs_to_the_console_only():
    env = S["grafana"]["environment"]
    for k in ("GF_ANALYTICS_REPORTING_ENABLED", "GF_ANALYTICS_CHECK_FOR_UPDATES", "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES",
              "GF_PLUGINS_PREINSTALL_DISABLED", "GF_NEWS_NEWS_FEED_ENABLED", "GF_SNAPSHOTS_EXTERNAL_ENABLED"):
        assert env[k] == ("true" if k == "GF_PLUGINS_PREINSTALL_DISABLED" else "false"), k
    assert env["GF_LOG_MODE"] == "console"  # the root is read-only: the default file handler cannot open /var/log/grafana


def test_prometheus_is_not_published_and_keeps_15d_or_1gb():
    cmd = " ".join(S["prometheus"]["command"])
    assert "--storage.tsdb.retention.time=15d" in cmd and "--storage.tsdb.retention.size=1GB" in cmd
    assert "--enable-feature=exemplar-storage" in cmd
    cfg = yaml.safe_load((DEPLOY / "prometheus" / "prometheus.yml").read_text())
    assert cfg["global"]["scrape_interval"] == "15s"
    assert [(j["job_name"], j["static_configs"][0]["targets"]) for j in cfg["scrape_configs"]] == [
        ("otel-collector", ["otel-collector:8889"]), ("otel-collector-self", ["otel-collector:8888"])]
    assert "honor_labels" not in cfg["scrape_configs"][1]  # the collector's own metrics keep the scrape's job and instance
    assert cfg["rule_files"] == ["/etc/prometheus/rules.yml", "/etc/prometheus/rules.assistant.yml"]
    for f in ("rules.yml", "rules.assistant.yml"):  # filled by the dashboards task; tests/test_grafana_provisioning.py checks them
        assert yaml.safe_load((DEPLOY / "prometheus" / f).read_text())["groups"]


def test_collector_has_no_traces_pipeline_and_exports_openmetrics():
    cfg = yaml.safe_load((DEPLOY / "otel" / "collector.yaml").read_text())
    assert set(cfg["service"]["pipelines"]) == {"metrics", "logs"}
    assert cfg["exporters"]["prometheus"]["enable_open_metrics"] is True
    # the SDK exports every 15 s: a series dropped one minute after its last export ends a dead process's series fast
    assert cfg["exporters"]["prometheus"]["metric_expiration"] == "1m"


def test_collector_serves_its_own_metrics_for_prometheus_only():
    cfg = yaml.safe_load((DEPLOY / "otel" / "collector.yaml").read_text())
    assert cfg["service"]["telemetry"]["metrics"]["readers"] == [
        {"pull": {"exporter": {"prometheus": {"host": "0.0.0.0", "port": 8888}}}}]
    assert "ports" not in S["otel-collector"]  # 8888 and 8889 stay on the internal networks
    assert not [e for e in cfg["exporters"] if "jaeger" in e]


def test_config_mounted_read_only_and_the_receivers_are_the_ones_compose_names():
    assert "./otel/collector.yaml:/etc/otelcol/config.yaml:ro" in S["otel-collector"]["volumes"]
    assert "./prometheus:/etc/prometheus:ro" in S["prometheus"]["volumes"]
    cfg = yaml.safe_load((DEPLOY / "otel" / "collector.yaml").read_text())
    assert cfg["receivers"]["otlp"]["protocols"] == {"http": {"endpoint": "0.0.0.0:4318"}}
    assert cfg["exporters"]["prometheus"]["endpoint"] == "0.0.0.0:8889"
    for p in cfg["service"]["pipelines"].values():
        assert p["processors"][0] == "memory_limiter", p


def test_no_service_waits_for_the_collector_and_it_holds_no_secret():
    assert not any("otel-collector" in (s.get("depends_on") or {}) for s in S.values())
    assert "secrets" not in S["otel-collector"] and "secrets" not in S["prometheus"]


def test_telemetry_is_off_by_default_and_only_the_otel_overlay_turns_it_on():
    """No fixed OTEL_ setting in any default file: without `stack.sh otel` no service exports, so no export errors and no
    flush wait at a job's end. compose.otel.yaml sets the collector's address and the compose name, nothing else. compose.mcp-apps.yaml
    names its services (which compose.otel.yaml cannot, without that overlay) and takes the address from STACK_OTEL_ENDPOINT, empty unless stack.sh otel."""
    for f in DEPLOY.glob("compose*.yaml"):
        if f.name not in ("compose.otel.yaml", "compose.mcp-apps.yaml"):
            assert "OTEL_" not in f.read_text(), f.name
    over = yaml.safe_load((DEPLOY / "compose.otel.yaml").read_text())["services"]
    assert set(over) == {"callstate", "console", "memory", "knowledge", "agent", "studio", "observer", "studio-assistant"}
    for name, d in over.items():
        assert set(d) == {"environment"}, name
        assert d["environment"] == {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://otel-collector:4318", "OTEL_SERVICE_NAME": name}


def test_every_otel_overlay_service_exists_in_the_base_file():
    """A key in compose.otel.yaml for a service only another overlay defines would break `stack.sh otel` without that overlay."""
    over = yaml.safe_load((DEPLOY / "compose.otel.yaml").read_text())["services"]
    assert set(over) <= set(S)


def test_the_mcp_apps_services_take_the_collector_address_only_from_stack_otel_endpoint():
    apps = yaml.safe_load((DEPLOY / "compose.mcp-apps.yaml").read_text())["services"]
    for name in ("mcp", "crm", "delivery"):
        env = apps[name]["environment"]
        assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "${STACK_OTEL_ENDPOINT:-}" and env["OTEL_SERVICE_NAME"] == name
    assert not [k for k, v in apps.items() if "customer" in k]


def test_a_held_image_licence_row_carries_the_manifest_version():
    """THIRD_PARTY_LICENSES.md names the same version the manifest source line records, not a pointer to the manifest."""
    import re
    rows = [[c.strip() for c in ln.strip("|\n").split("|")] for ln in (DEPLOY.parent / "THIRD_PARTY_LICENSES.md").read_text().splitlines() if ln.startswith("| ")]
    held = [i for i in tomllib.loads((DEPLOY / "manifest.toml").read_text())["image"] if i.get("approved") is False]
    assert held
    for i in held:
        version = re.search(r"\bv?\d+\.\d+\.\d+\b", i["source"])
        leaf = i["ref"].split("@")[0].rsplit("/", 1)[-1]
        row = [r for r in rows if r[0].rsplit("/", 1)[-1] == leaf]
        assert version and len(row) == 1, i["name"]
        assert row[0][1] == version.group(0), f"{i['name']}: licence row says {row[0][1]!r}, manifest says {version.group(0)!r}"


def _kept_keys():
    cfg = yaml.safe_load((DEPLOY / "otel" / "collector.yaml").read_text())
    stmts = cfg["processors"]["transform/metric_labels"]["metric_statements"]
    assert len(stmts) == 1 and stmts[0]["context"] == "datapoint" and len(stmts[0]["statements"]) == 1
    stmt = stmts[0]["statements"][0].replace("[ ", "[").replace(" ]", "]")
    assert stmt.startswith("keep_keys(attributes, [") and stmt.endswith("])"), stmt
    return cfg, [k.strip().strip('"') for k in stmt[len("keep_keys(attributes, ["):-2].split(",")]


def test_the_collector_keeps_exactly_the_metric_label_keys_the_services_export():
    """Defence in depth: 4318 is open on the offline network, so the collector drops every datapoint attribute off the list
    synapse/otel.py allows (resource attributes are untouched: service.name and service.instance.id become job and instance)."""
    from synapse.otel import DOMAIN_KEYS, METRIC_KEYS
    cfg, kept = _kept_keys()
    assert len(kept) == len(set(kept))
    assert set(kept) == set(METRIC_KEYS) | set(DOMAIN_KEYS), (
        "in otel.py only: %s; in the collector only: %s" % (sorted((set(METRIC_KEYS) | set(DOMAIN_KEYS)) - set(kept)),
                                                            sorted(set(kept) - set(METRIC_KEYS) - set(DOMAIN_KEYS))))
    procs = cfg["service"]["pipelines"]["metrics"]["processors"]
    assert procs == ["memory_limiter", "transform/metric_labels", "batch"]
    assert "transform/metric_labels" not in cfg["service"]["pipelines"]["logs"]["processors"]  # logs: MaskLogs in the process, no collector processor for them
