"""The collector, Prometheus and Grafana in deploy/compose.yaml: offline, small, pinned, and nothing waits for the collector."""
import sys
import tomllib

import yaml
from scan_roots import DEPLOY, scan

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


def test_every_otel_image_runs_only_behind_the_otel_profile():
    """Telemetry stays opt-in: every service of the three otel images carries exactly profiles [otel], no other service carries
    it, and all three images are approved and digest-pinned like any other."""
    entries = [e for e in tomllib.loads((DEPLOY / "manifest.toml").read_text())["image"] if e["name"] in NEW]
    assert len(entries) == 3 and all(e["approved"] is True for e in entries)
    refs = {e["ref"] for e in entries}
    services = {n for n, d in S.items() if d.get("image") in refs}
    assert services == set(NEW)
    assert all(S[n]["profiles"] == ["otel"] for n in services)
    assert {n for n, d in S.items() if "otel" in (d.get("profiles") or [])} == services
    assert all("@sha256:" in S[n]["image"] for n in services)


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


def test_collector_exports_openmetrics_and_forwards_only_builder_turns_to_langfuse():
    """Builder chat traces only: studio-assistant sends its spans here with no key, and the collector, which alone holds the
    Langfuse key, forwards the assistant.turn family and nothing else (the filter is defence in depth behind 4319's token)."""
    cfg = yaml.safe_load((DEPLOY / "otel" / "collector.yaml").read_text())
    assert set(cfg["service"]["pipelines"]) == {"metrics", "logs", "traces"}
    assert cfg["service"]["pipelines"]["traces"] == {"receivers": ["otlp/builder_traces"], "exporters": ["otlp_http/langfuse"],
                                                     "processors": ["memory_limiter", "filter/builder_turns", "transform/span_keys", "transform/span_io", "batch"]}
    f = cfg["processors"]["filter/builder_turns"]
    assert f["error_mode"] == "propagate"  # an erroring condition fails the batch, never lets it through
    assert f["traces"] == {"span": ['resource.attributes["service.name"] != "studio-assistant"',
                                    'name != "assistant.turn" and name != "llm_request"'],
                           "spanevent": ["true"]}
    assert cfg["processors"]["transform/span_keys"]["error_mode"] == cfg["processors"]["transform/span_io"]["error_mode"] == "propagate"
    e = cfg["exporters"]["otlp_http/langfuse"]
    assert e["traces_endpoint"] == "${env:LANGFUSE_HOST}/api/public/otel/v1/traces" and set(e) <= {
        "traces_endpoint", "auth", "headers", "compression", "timeout", "tls"}
    assert e["auth"] == {"authenticator": "basicauth/langfuse"} and e["headers"] == {"x-langfuse-ingestion-version": "4"}
    assert e["compression"] == "none"
    # TLS files only under STACK_MTLS=1 (compose.mtls.yaml sets them); empty in the plain stack, where no certificate exists
    assert e["tls"] == {"ca_file": "${env:LANGFUSE_TLS_CA_FILE:-}", "cert_file": "${env:LANGFUSE_TLS_CERT_FILE:-}",
                        "key_file": "${env:LANGFUSE_TLS_KEY_FILE:-}", "reload_interval": "30s"}
    assert cfg["service"]["extensions"] == ["basicauth/langfuse", "bearertokenauth/builder"]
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


def test_no_service_waits_for_the_collector_and_it_holds_its_secrets_as_files():
    assert not any("otel-collector" in (s.get("depends_on") or {}) for s in S.values())
    assert S["otel-collector"]["secrets"] == ["langfuse_secret_key", "otel_traces_token"] and "secrets" not in S["prometheus"]
    env = S["otel-collector"]["environment"]
    assert set(env) == {"GOMEMLIMIT", "LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY"}  # the secret is never an env value
    assert env["LANGFUSE_HOST"] == "http://langfuse-web:3000" and env["LANGFUSE_PUBLIC_KEY"].startswith("${LANGFUSE_PUBLIC_KEY:?")
    cfg = yaml.safe_load((DEPLOY / "otel" / "collector.yaml").read_text())
    assert cfg["extensions"]["basicauth/langfuse"] == {"client_auth": {
        "username": "${env:LANGFUSE_PUBLIC_KEY}", "password": "${file:/run/secrets/langfuse_secret_key}"}}


def test_spans_enter_only_through_the_token_gated_receiver():
    """4318 takes metrics and logs from every container on offline and has no traces pipeline, so a keyless container's span is
    refused there. Spans enter only on 4319, which requires the bearer token that only the collector and studio-assistant mount."""
    cfg = yaml.safe_load((DEPLOY / "otel" / "collector.yaml").read_text())
    assert set(cfg["receivers"]) == {"otlp", "otlp/builder_traces"}
    assert cfg["receivers"]["otlp"]["protocols"] == {"http": {"endpoint": "0.0.0.0:4318"}}
    assert cfg["receivers"]["otlp/builder_traces"]["protocols"] == {
        "http": {"endpoint": "0.0.0.0:4319", "auth": {"authenticator": "bearertokenauth/builder"}}}
    # the token is the compose secret file, never an inline value; the extension re-reads the file when it changes
    assert cfg["extensions"]["bearertokenauth/builder"] == {"filename": "/run/secrets/otel_traces_token"}
    for name, pipe in cfg["service"]["pipelines"].items():
        if name.split("/")[0] == "traces":
            assert pipe["receivers"] == ["otlp/builder_traces"], name
        else:
            assert pipe["receivers"] == ["otlp"], name


def test_only_the_collector_and_the_assistant_hold_the_traces_token():
    """The token is a mode-600 file stack.sh makes (SECRET_FILES), mounted as a compose secret into the collector (base file) and
    into studio-assistant only with telemetry on (compose.otel.yaml), and read from the file: no env value carries it."""
    assert BASE["secrets"]["otel_traces_token"] == {"file": "${SECRETS_DIR:-../.secrets}/otel/traces_token"}
    holders = set()
    for name, doc in _compose_files().items():
        for svc, d in (doc.get("services") or {}).items():
            if [x for x in d.get("secrets") or [] if "traces_token" in str(x)] or [v for v in d.get("volumes") or [] if "traces_token" in str(v)]:
                holders.add(svc)
            assert not [k for k, v in (d.get("environment") or {}).items() if "TRACES_TOKEN" in k and not k.endswith("_FILE")], (name, svc)
    assert holders == {"otel-collector", "studio-assistant"}
    a = yaml.safe_load((DEPLOY / "compose.otel.yaml").read_text())["services"]["studio-assistant"]
    assert a["secrets"] == ["otel_traces_token"]
    assert a["environment"]["OTEL_TRACES_TOKEN_FILE"] == "/run/secrets/otel_traces_token"
    assert a["environment"]["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] == "http://otel-collector:4319/v1/traces"


def _compose_files():
    sys.path.insert(0, str(DEPLOY.parent / "scripts"))
    from check_compose_secrets import _Loader  # safe YAML plus compose's !override tag
    return {f.name: yaml.load(f.read_text(), Loader=_Loader) or {} for f in DEPLOY.glob("compose*.yaml")}


def test_the_assistant_holds_no_langfuse_key_in_any_compose_file():
    """Owner ruling 2026-12-14: the process that runs model-chosen tool calls holds no Langfuse key; its spans go to the collector."""
    seen = 0
    for name, doc in _compose_files().items():
        a = (doc.get("services") or {}).get("studio-assistant")
        if a is None:
            continue
        seen += 1
        assert not [k for k in (a.get("environment") or {}) if k.startswith("LANGFUSE_")], name
        assert not [x for x in (a.get("secrets") or []) if "langfuse" in str(x)], name
        assert not [v for v in a.get("volumes") or [] if "langfuse" in str(v)], name
    assert seen >= 3  # base, otel and mtls
    mtls = _compose_files()["compose.mtls.yaml"]["services"]["langfuse-tls"]["command"]
    assert "studio-assistant" not in mtls[mtls.index("--listen-mtls") + 1].rsplit(":", 1)[1].split(",")


def test_the_collector_forwards_exactly_the_span_keys_the_assistant_exports():
    """The allow-list for span attributes is the code's (tracing.COLLECTOR_SPAN_KEYS); the resource keeps service.name only."""
    from synapse.tracing import COLLECTOR_SPAN_KEYS
    cfg = yaml.safe_load((DEPLOY / "otel" / "collector.yaml").read_text())
    span, resource = cfg["processors"]["transform/span_keys"]["trace_statements"]
    assert span["context"] == "span" and resource == {"context": "resource", "statements": ['keep_keys(attributes, ["service.name"])']}
    stmt = span["statements"][0]
    stmt = stmt.replace("[ ", "[").replace(" ]", "]")
    assert stmt.startswith("keep_keys(attributes, [") and stmt.endswith("])"), stmt
    kept = [k.strip().strip('"') for k in stmt[len("keep_keys(attributes, ["):-2].split(",")]
    assert len(kept) == len(set(kept)) and set(kept) == COLLECTOR_SPAN_KEYS, sorted(set(kept) ^ COLLECTOR_SPAN_KEYS)


def test_the_collector_builds_langfuse_input_and_output_from_kept_keys_only():
    """Langfuse shows "undefined" for a span with no input or output: the collector sets both on every Builder span, reading only
    keys transform/span_keys kept and checked, and a token count only when it is an integer, so no text a worker sent rides them."""
    import re
    from synapse.tracing import COLLECTOR_SPAN_KEYS, LF_INPUT, LF_OUTPUT
    cfg = yaml.safe_load((DEPLOY / "otel" / "collector.yaml").read_text())
    [span] = cfg["processors"]["transform/span_io"]["trace_statements"]
    assert span["context"] == "span"
    stmts = span["statements"]
    read = {k for st in stmts for k in re.findall(r'attributes\["([^"]+)"\]', st)} - {LF_INPUT, LF_OUTPUT}
    assert read <= COLLECTOR_SPAN_KEYS, read - COLLECTOR_SPAN_KEYS
    assert stmts[0].startswith(f'set(attributes["{LF_INPUT}"]') and " where " not in stmts[0]  # every span gets both
    assert any(st.startswith(f'set(attributes["{LF_OUTPUT}"]') and " where " not in st for st in stmts)
    assert all('IsInt(attributes["' + k + '"])' in st for st in stmts for k in read if k.startswith("gen_ai.usage.") and k in st)


def test_the_collector_deletes_a_kept_string_whose_value_does_not_fit_its_shape():
    """A token holder could still send any string under a kept key, so each kept string key has one shape (tracing.COLLECTOR_SPAN_SHAPES)
    and the collector deletes the key when the value does not fit: no free text, forged cost or odd model reaches Langfuse.
    The token counts are numbers and need none."""
    import json
    import re
    import typing
    from synapse.console.studio_api import SID
    from synapse.otel import DOMAIN_KEYS
    from synapse.providers.config import MODEL_ID
    from synapse.tracing import COLLECTOR_SPAN_KEYS, COLLECTOR_SPAN_SHAPES, ZERO_COST
    from synapse.usage import UsageEvent
    cfg = yaml.safe_load((DEPLOY / "otel" / "collector.yaml").read_text())
    _keep, *guards = cfg["processors"]["transform/span_keys"]["trace_statements"][0]["statements"]
    # IsMatch is unanchored in Go; Go's $ matches only at the very end, so a trailing newline does not fit
    assert guards == [f'delete_key(attributes, "{k}") where attributes["{k}"] != nil and not IsMatch(attributes["{k}"], '
                      f'{json.dumps("^(?:" + p + ")$")})' for k, p in sorted(COLLECTOR_SPAN_SHAPES.items())]
    assert set(COLLECTOR_SPAN_SHAPES) == {k for k in COLLECTOR_SPAN_KEYS if not k.startswith("gen_ai.usage.")}
    shape = {k: re.compile(p) for k, p in COLLECTOR_SPAN_SHAPES.items()}
    assert shape["langfuse.session.id"].pattern == shape["gen_ai.conversation.id"].pattern == SID.pattern  # the studio chat id
    assert shape["gen_ai.request.model"].pattern == MODEL_ID.pattern
    turn = set(DOMAIN_KEYS["synapse.assistant.status"].pattern.split("|"))
    assert set(shape["synapse.outcome"].pattern.split("|")) == turn | set(typing.get_args(UsageEvent.__annotations__["outcome"]))
    assert shape["langfuse.observation.cost_details"].fullmatch(ZERO_COST)
    assert not shape["langfuse.observation.cost_details"].fullmatch('{"input": 9, "output": 0, "total": 9}')
    assert shape["gen_ai.operation.name"].pattern == "chat" and shape["langfuse.observation.type"].pattern == "generation"
    for p in COLLECTOR_SPAN_SHAPES.values():  # RE2 (Go) takes no escaped space and no lookaround: keep the shapes plain
        assert "\\ " not in p and "(?=" not in p and "(?!" not in p and "(?<" not in p, p


def test_telemetry_is_off_by_default_and_only_the_otel_overlay_turns_it_on():
    """No fixed OTEL_ setting in any default file: without `stack.sh otel` no service exports, so no export errors and no
    flush wait at a job's end. compose.otel.yaml sets the collector's address and the compose name, nothing else. compose.mcp-apps.yaml
    names its services (which compose.otel.yaml cannot, without that overlay) and takes the address from STACK_OTEL_ENDPOINT, empty unless stack.sh otel."""
    for f in scan(DEPLOY, "compose*.yaml", 10, recursive=False):
        if f.name not in ("compose.otel.yaml", "compose.mcp-apps.yaml"):
            assert "OTEL_" not in f.read_text(), f.name
    over = yaml.safe_load((DEPLOY / "compose.otel.yaml").read_text())["services"]
    assert set(over) == {"callstate", "console", "memory", "knowledge", "agent", "studio", "observer", "studio-assistant"}
    for name, d in over.items():
        plain = {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://otel-collector:4318", "OTEL_SERVICE_NAME": name}
        if name == "studio-assistant":  # its spans go to the token-gated receiver (test_only_the_collector_and_the_assistant_hold_the_traces_token)
            assert set(d) == {"environment", "secrets"}
            assert d["environment"] == {**plain, "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://otel-collector:4319/v1/traces",
                                        "OTEL_TRACES_TOKEN_FILE": "/run/secrets/otel_traces_token"}
            continue
        assert set(d) == {"environment"}, name
        assert d["environment"] == plain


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


def test_an_otel_image_licence_row_carries_the_manifest_version():
    """THIRD_PARTY_LICENSES.md names the same version the manifest source line records, not a pointer to the manifest."""
    import re
    rows = [[c.strip() for c in ln.strip("|\n").split("|")] for ln in (DEPLOY.parent / "THIRD_PARTY_LICENSES.md").read_text().splitlines() if ln.startswith("| ")]
    images = [i for i in tomllib.loads((DEPLOY / "manifest.toml").read_text())["image"] if i["name"] in NEW]
    assert len(images) == 3
    for i in images:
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
