"""Grafana provisioning, the seven dashboards and the Prometheus rules are code: every query names a series the code can emit,
only allow-listed labels, no ids, no credentials. promtool is not on the build host, so the rules are checked here."""
import inspect
import json
import re
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from synapse import otel, tracing
from synapse.pki.spec import CA_ROLL_BEFORE, LEAF_RENEW_BEFORE
from scan_roots import SYNAPSE, scan

ROOT = Path(__file__).resolve().parents[1]
GRAFANA = ROOT / "deploy" / "grafana"
PROM = ROOT / "deploy" / "prometheus"
DASH = {p.stem: json.loads(p.read_text()) for p in sorted((GRAFANA / "dashboards").glob("*.json"))}
STEMS = {"platform-health", "calls-and-flows", "builder-assistant", "guardrails-and-humans", "cost", "certificates",
         "latency-and-throughput"}
RULE_FILES = ("rules.yml", "rules.assistant.yml")  # the Builder alerts sit apart, as the Builder dashboard does

# livekit-agents' own histograms in seconds (otel_metrics.py), without the _seconds suffix: each name is checked against the installed source below
LIVEKIT_SERIES = {
    "lk_agents_turn_e2e_latency": "lk.agents.turn.e2e_latency",
    "lk_agents_turn_llm_ttft": "lk.agents.turn.llm_ttft",
    "lk_agents_turn_tts_ttfb": "lk.agents.turn.tts_ttfb",
    "lk_agents_turn_end_of_turn_delay": "lk.agents.turn.end_of_turn_delay",
    "lk_agents_turn_transcription_delay": "lk.agents.turn.transcription_delay",
    "lk_agents_event_loop_blocked_duration": "lk.agents.event_loop.blocked_duration",
}
# livekit-agents' own counters (no unit): the exporter adds _total
LIVEKIT_COUNTERS = {
    "lk_agents_usage_llm_input_tokens_total": "lk.agents.usage.llm_input_tokens",
    "lk_agents_usage_llm_input_cached_tokens_total": "lk.agents.usage.llm_input_cached_tokens",
}
SCRAPE = {"up", "scrape_samples_scraped", "scrape_duration_seconds", "ALERTS"}  # made by Prometheus itself
# The collector's own counters (job otel-collector-self), as 0.159 serves them on 8888: no _total suffix (seen live, Task 13).
COLLECTOR_SELF = {"otelcol_receiver_refused_metric_points", "otelcol_receiver_refused_log_records",
                  "otelcol_exporter_send_failed_metric_points", "otelcol_exporter_send_failed_log_records"}
COLLECTOR_LABELS = {"receiver", "exporter"}  # on otelcol_* only
ALERT_LABELS = {"alertname", "alertstate", "severity"}  # on ALERTS only
KEYWORDS = {"and", "or", "unless", "by", "without", "on", "ignoring", "group_left", "group_right", "bool", "offset"}
# instance is the process's service.instance.id: a fresh one per livekit job, so per call
FORBIDDEN_LABEL = re.compile(r"call_id|session|customer|room|user|admin|trace_id|otel_scope_name|instance|.+_id$")
UNIT = {"s": "_seconds", "By": "_bytes"}


def series_from_code() -> set[str]:
    """Every Prometheus series the code can emit, from the instrument creation and the count/observe call sites."""
    found = {}  # otel name -> (kind, unit)
    for f in scan(SYNAPSE, "*.py", 400):
        text = f.read_text()
        for m in re.finditer(r'\b(?:otel\.)?(count|observe|gauge)\(\s*(?:__name__|scope),\s*"([a-z][a-z0-9_.]*)"', text):
            u = re.search(r'unit="([^"]*)"', text[m.end():m.end() + 500])
            found[m.group(2)] = ({"count": "counter", "observe": "histogram"}.get(m.group(1), "gauge"), u.group(1) if u else "")
    for m in re.finditer(r'create_(\w+)\(\s*"([a-z][a-z0-9_.]*)",\s*unit="([^"]*)"', (ROOT / "synapse/otel.py").read_text()):
        found[m.group(2)] = (m.group(1), m.group(3))
    out = set()
    for name, (kind, unit) in found.items():
        base = name.replace(".", "_") + UNIT.get(unit, "")
        if kind in ("counter", "observable_counter"):
            out.add(base + "_total")
        elif kind == "histogram":
            out |= {base + s for s in ("_bucket", "_sum", "_count")}
        else:
            out.add(base)
    return out


def rule_groups() -> list[dict]:
    return [g for f in RULE_FILES for g in yaml.safe_load((PROM / f).read_text())["groups"]]


def dashboard_exprs():
    for stem, d in DASH.items():
        for p in d["panels"]:
            for t in p.get("targets", []):
                yield f"{stem}.json", p["title"], t["expr"]


def all_exprs():
    yield from dashboard_exprs()
    for f in RULE_FILES:
        for g in yaml.safe_load((PROM / f).read_text())["groups"]:
            for r in g["rules"]:
                yield f, r["alert"], r["expr"]


def parse(expr: str):
    """(metric names, label names used in matchers and by/without) of one PromQL expression."""
    e = re.sub(r'"[^"]*"|\$__\w+', '""', expr)  # strings, and Grafana's variables ($__interval after offset)
    labels = set(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:=~|!~|!=|=)", " ".join(re.findall(r"\{([^}]*)\}", e))))
    for g in re.findall(r"\b(?:by|without)\s*\(([^)]*)\)", e):
        labels |= {x.strip() for x in g.split(",") if x.strip()}
    e = re.sub(r"\{[^}]*\}|\[[^\]]*\]|\b(?:by|without|on|ignoring|group_left|group_right)\s*\([^)]*\)", " ", e)
    e = re.sub(r"\b\d[\w.]*", " ", e)  # numbers, 1e6 and 0.95 too
    names = {t for t in re.findall(r"[A-Za-z_:][A-Za-z0-9_:]*(?!\w)(?!\s*\()", e)} - KEYWORDS
    return names, labels


def test_seven_dashboards_load_as_json_with_stable_uids_and_prom_datasource():
    assert set(DASH) == STEMS
    for stem, d in DASH.items():
        assert d["uid"] == f"synapse-{stem}" and d["title"], stem
        assert d["panels"], stem
        for p in d["panels"]:
            assert p["title"], (stem, p)
            if p["type"] not in ("text", "row"):
                assert p["datasource"] == {"type": "prometheus", "uid": "prom"}, (stem, p["title"])
                for t in p["targets"]:
                    assert t["datasource"] == {"type": "prometheus", "uid": "prom"}, (stem, p["title"])


def test_every_promql_metric_name_is_a_known_series():
    known = series_from_code() | {b + "_seconds" + s for b in LIVEKIT_SERIES for s in ("_bucket", "_sum", "_count")} | SCRAPE \
        | COLLECTOR_SELF | set(LIVEKIT_COUNTERS)
    for f, title, expr in all_exprs():
        names, _ = parse(expr)
        assert names, (f, title)
        for n in names:
            assert n in known, f"{f}: {title}: dangling series {n}"


def assistant_labels() -> dict[str, set[str]]:
    """Prometheus name of each synapse.assistant.* series -> the label keys its call site passes (a literal attrs dict)."""
    out = {}
    for f in scan(SYNAPSE, "*.py", 400):
        for m in re.finditer(r'\b(count|observe)\(\s*__name__,\s*"(synapse\.assistant\.[a-z_.]+)"([^\n]*)', f.read_text()):
            attrs = re.search(r"attrs=\{([^}]*)\}", m.group(3))
            keys = {k.replace(".", "_") for k in re.findall(r'"([a-z][a-z0-9_.]*)"\s*:', attrs.group(1))} if attrs else set()
            base = m.group(2).replace(".", "_")
            for s in ("_total",) if m.group(1) == "count" else ("_bucket", "_sum", "_count"):
                out[base + s] = keys
    return out


def test_assistant_queries_use_the_registered_names_and_labels():
    """The Builder series are the ones the assistant worker and otel.py emit, grouped only by the labels they carry."""
    code = assistant_labels()
    assert set(code) == {n for n in series_from_code() if n.startswith("synapse_assistant_")}
    assert code["synapse_assistant_turns_total"] == {"synapse_assistant_status"}
    assert code["synapse_assistant_cap_hits_total"] == code["synapse_assistant_soft_limit_total"] == {"synapse_cap"}
    assert code["synapse_assistant_tool_rounds_bucket"] == code["synapse_assistant_counted_tokens_bucket"] == set()
    used = set()
    for f, title, expr in all_exprs():
        names, labels = parse(expr)
        mine = {n for n in names if n.startswith("synapse_assistant_")}
        used |= mine
        if mine and mine == names:
            assert labels - {"le"} <= set().union(*(code[n] for n in mine)), (f, title, labels)
    assert used == {"synapse_assistant_turns_total", "synapse_assistant_counted_tokens_bucket", "synapse_assistant_cap_hits_total",
                    "synapse_assistant_soft_limit_total", "synapse_assistant_tool_rounds_bucket"}


def test_the_code_scan_finds_the_series_the_dashboards_lean_on():
    code = series_from_code()
    for n in ("synapse_moments_total", "synapse_tool_duration_seconds_bucket", "synapse_cost_total", "synapse_cert_expiry_seconds",
              "synapse_call_events_total", "synapse_call_duration_seconds_count", "synapse_budget_refusals_total",
              "synapse_escalation_to_human_total", "synapse_call_faults_total", "synapse_observer_readings_total",
              "gen_ai_client_token_usage_sum", "http_server_request_duration_seconds_bucket", "process_memory_usage_bytes",
              "process_cpu_time_seconds_total", "synapse_assistant_soft_limit_total", "synapse_turn_stage_seconds_bucket",
              "synapse_turns_total", "synapse_call_longest_dead_air_seconds_bucket", "synapse_calls_active", "synapse_calls_capacity",
              "synapse_callstate_lock_wait_seconds_bucket"):
        assert n in code, n


def test_livekit_series_exist_in_the_installed_source():
    src = next((ROOT / ".venv/lib").glob("python*/site-packages/livekit/agents/telemetry/otel_metrics.py")).read_text()
    for prom, otel_name in {**LIVEKIT_SERIES, **LIVEKIT_COUNTERS}.items():
        assert f'"{otel_name}"' in src, otel_name
        assert prom.startswith(otel_name.replace(".", "_")), prom


def test_assistant_names_stay_in_the_assistant_files():
    for stem in STEMS - {"builder-assistant"}:
        text = (GRAFANA / "dashboards" / f"{stem}.json").read_text()
        assert "synapse_assistant" not in text, stem
    assert "synapse_assistant" not in (PROM / "rules.yml").read_text()


def test_no_query_matches_on_an_id_shaped_label_and_every_label_is_allow_listed():
    allowed = {k.replace(".", "_") for k in otel.METRIC_KEYS | set(otel.DOMAIN_KEYS)} | {"job", "le"}
    for f, title, expr in all_exprs():
        names, labels = parse(expr)
        extra = (COLLECTOR_LABELS if names and all(n.startswith("otelcol_") for n in names) else set()) \
            | (ALERT_LABELS if names == {"ALERTS"} else set())
        for lb in labels:
            assert not FORBIDDEN_LABEL.fullmatch(lb), (f, title, lb)
            assert lb in allowed | extra, (f, title, lb)


def moment_names() -> set[str]:
    """emit_span's names, and a stage span counted as a moment (turn_trace: `if name == "handoff": _count_moment(...)`)."""
    return {m for f in scan(SYNAPSE, "*.py", 400)
            for m in re.findall(r'emit_span\(\s*"([a-z][a-z0-9_.]*)"|if name == "([a-z][a-z0-9_.]*)":[^\n]*\n\s*_count_moment\(', f.read_text())
            for m in m if m}


TOKEN_TYPES = {"input", "output", "cache_read", "cache_creation"}  # otel.genai's, and livekit's input and output


def value_ok(label: str, value: str) -> bool:
    """A matcher value is in its label's closed set: the shape otel.py gives the key, the moment names the code emits."""
    if value.startswith("$"):  # a dashboard variable: its values come from label_values (test_variables_read_known_series)
        return re.fullmatch(r"\$[a-z]+", value) is not None
    if label == "le":  # a bucket edge of the turn histograms, as Prometheus 2 ("2") or 3 ("2.0") writes it
        return any(value in (f"{b:g}", f"{float(b)}") for b in otel.TURN_BUCKETS)
    if label == "http_route":  # a route template the services declare
        return any(f'"{value}"' in f.read_text() for f in scan(SYNAPSE, "*.py", 400))
    if label == "synapse_moment":
        return value in moment_names()
    if label == "gen_ai_token_type":
        return value in TOKEN_TYPES and f'"{value}"' in inspect.getsource(otel.genai)
    if label == "http_response_status_code":
        return re.fullmatch(r"[1-5][0-9.]{2}", value) is not None
    if label == "job":  # a scrape job, or a service's own name (honor_labels keeps the job the collector sets from it)
        services = {d["environment"]["OTEL_SERVICE_NAME"] for d in yaml.safe_load((ROOT / "deploy/compose.otel.yaml").read_text())["services"].values()
                    if "OTEL_SERVICE_NAME" in (d.get("environment") or {})}
        return value in services | {j["job_name"] for j in yaml.safe_load((PROM / "prometheus.yml").read_text())["scrape_configs"]}
    if label == "alertstate":
        return value in ("firing", "pending")
    shapes = {k.replace(".", "_"): v for k, v in {**otel._METRIC_SHAPES, **otel.DOMAIN_KEYS}.items()}
    return label in shapes and shapes[label].fullmatch(value) is not None


def matchers(expr: str):
    for body in re.findall(r'\{((?:[^}"]|"[^"]*")*)\}', expr):  # a quoted value may hold braces: a route template
        yield from re.findall(r'([A-Za-z_][A-Za-z0-9_]*)\s*(=~|!~|!=|=)\s*"([^"]*)"', body)


def test_every_matcher_value_is_in_its_labels_closed_set():
    """A typo (outcome "errors", moment "flow.nodes") matches nothing and the panel reads zero for ever."""
    for f, title, expr in all_exprs():
        for label, op, value in matchers(expr):
            if value == "" and op in ("=", "!="):
                continue
            for v in value.split("|") if op in ("=~", "!~") else [value]:
                assert value_ok(label, v), (f, title, label, v)


@pytest.mark.parametrize("label,value", [("synapse_tool_outcome", "errors"), ("synapse_moment", "flow.nodes"),
                                         ("gen_ai_token_type", "cache_write"), ("job", "agentz"), ("le", "2.25"),
                                         ("http_route", "/calls/{call_id}/recrod"), ("synapse_turn_stage", "e2e_server")])
def test_the_value_check_refuses_a_typo(label, value):
    assert not value_ok(label, value)


def test_no_credentials_or_urls_with_userinfo_anywhere_under_deploy_grafana():
    for p in scan(GRAFANA, "*", 8):
        if not p.is_file():
            continue
        text = p.read_text()
        assert not re.search(r"://[^/\s@]+:[^/\s@]+@", text), p
        assert not re.search(r"""["']?(password|secret|token|apikey|api_key)["']?\s*[:=]\s*["']?[^\s"'$,}]""", text, re.I), p


def test_dashboards_are_locked():
    prov = yaml.safe_load((GRAFANA / "provisioning/dashboards/synapse.yaml").read_text())["providers"]
    assert len(prov) == 1
    o = prov[0]["options"]
    assert prov[0]["allowUiUpdates"] is False and prov[0]["disableDeletion"] is True
    assert prov[0]["foldersFromFilesStructure"] is False and o["path"] == "/etc/grafana/dashboards"
    assert all(d["editable"] is False for d in DASH.values())


def test_exemplar_link_goes_to_langfuse_by_trace_id():
    ds = yaml.safe_load((GRAFANA / "provisioning/datasources/prometheus.yaml").read_text())["datasources"]
    assert len(ds) == 1 and ds[0]["uid"] == "prom" and ds[0]["type"] == "prometheus" and ds[0]["isDefault"] is True
    assert ds[0]["url"] == "http://prometheus:9090" and ds[0]["editable"] is False
    # true: Grafana's alert list shows a Prometheus data source's rules only when it manages alerts; Prometheus has no
    # ruler API, so the file rules stay read-only
    assert ds[0]["jsonData"]["manageAlerts"] is True
    [dest] = ds[0]["jsonData"]["exemplarTraceIdDestinations"]
    assert dest["name"] == "trace_id" and dest["url"] == "${SYNAPSE_TRACE_URL}/project/synapse/traces/$${__value.raw}"
    # the panels that have exemplars ask for them
    assert any(t.get("exemplar") for _, d in DASH.items() for p in d["panels"] for t in p.get("targets", []))


def test_exemplar_panels_say_what_is_counted():
    """Moments are all counted; an exemplar link exists only on an exported span. The title or description says so."""
    for stem, d in DASH.items():
        for p in d["panels"]:
            if any("synapse_moments_total" in t["expr"] for t in p.get("targets", [])):
                assert "all moments" in (p["title"] + p.get("description", "")).lower(), (stem, p["title"])
                assert "exported" in p.get("description", ""), (stem, p["title"])


def test_rules_have_the_seven_alerts_and_no_notifier():
    prom = yaml.safe_load((PROM / "prometheus.yml").read_text())
    assert "alerting" not in prom and "alertmanagers" not in (PROM / "prometheus.yml").read_text().replace("# ", "")
    assert set(prom["rule_files"]) == {f"/etc/prometheus/{f}" for f in RULE_FILES}
    rules = [r for g in rule_groups() for r in g["rules"]]
    names = {r["alert"] for r in rules}
    assert names >= {"ServiceAbsent", "HttpServerErrorShare", "ToolErrorShare", "CallFaults", "AssistantCapHits",
                     "BuilderCacheReadShareLow", "CertCaExpiring", "CertCaExpiringSoon", "CertLeafNotRenewed"}
    for r in rules:
        assert r["for"] and r["labels"]["severity"] in ("warning", "critical") and r["annotations"]["summary"], r["alert"]
        assert not any(FORBIDDEN_LABEL.fullmatch(x) for x in re.findall(r"\$labels\.(\w+)", r["annotations"]["summary"])), r["alert"]
    assert {r["alert"] for g in yaml.safe_load((PROM / "rules.assistant.yml").read_text())["groups"] for r in g["rules"]} == {
        "AssistantCapHits", "BuilderCacheReadShareLow"}
    assert prom["scrape_configs"][0]["honor_labels"] is True  # job and instance stay the service the collector names
    assert "honor_labels" not in prom["scrape_configs"][1]  # the collector's own metrics keep the scrape's labels


CERT_CLAUSE = re.compile(r'(min\()?synapse_cert_expiry_seconds\{synapse_cert_kind(=~?)"([^"]+)"\}(\))?\s*(<|>=)\s*(\d+)')


def cert_alerts(alert: str, left: dict[tuple[str, str], float]) -> int:
    """How many alerts a certificate rule raises over {(identity, kind): seconds left}. A rule is one clause or two joined
    by `and`; a clause is `[min(]synapse_cert_expiry_seconds{synapse_cert_kind<=|=~>"<kinds>"}[)] <|>= <seconds>`."""
    expr = next(r["expr"] for g in rule_groups() for r in g["rules"] if r["alert"] == alert)
    clauses = [CERT_CLAUSE.fullmatch(c.strip()) for c in expr.split(" and ")]
    assert all(clauses), expr
    ok = {"<": float.__lt__, ">=": float.__ge__}
    fired = []
    for m in clauses:
        sel = {k: v for k, v in left.items() if re.fullmatch(m.group(3), k[1])}
        if m.group(1):  # min(): one series with no labels
            sel = {(): min(sel.values())} if sel else {}
        fired.append({k for k, v in sel.items() if ok[m.group(5)](float(v), float(m.group(6)))})
    out = set.intersection(*fired)  # `and` keeps the left series whose labels a right series has
    return len(out)


def cert_alert_fires(alert: str, kind: str, seconds_left: float) -> bool:
    return cert_alerts(alert, {("console", kind): seconds_left}) > 0


DAY, HOUR = 86400, 3600


def test_cert_alerts_use_the_pki_windows():
    assert CA_ROLL_BEFORE == timedelta(days=30) and LEAF_RENEW_BEFORE == timedelta(hours=8)
    ca, leaf = int(CA_ROLL_BEFORE.total_seconds()), int(LEAF_RENEW_BEFORE.total_seconds())
    exprs = {r["alert"]: r for g in rule_groups() for r in g["rules"]}
    assert f"< {ca}" in exprs["CertCaExpiring"]["expr"] and exprs["CertCaExpiring"]["labels"]["severity"] == "warning"
    assert f">= {7 * DAY}" in exprs["CertCaExpiring"]["expr"]  # under 7 days only the critical one fires
    assert exprs["CertCaExpiringSoon"]["expr"].endswith(f"< {7 * DAY}") and exprs["CertCaExpiringSoon"]["labels"]["severity"] == "critical"
    assert exprs["CertLeafNotRenewed"]["expr"].endswith(f"< {leaf}") and exprs["CertLeafNotRenewed"]["labels"]["severity"] == "critical"


@pytest.mark.parametrize("alert,kind,left,fires", [
    ("CertCaExpiring", "ca", 31 * DAY, False), ("CertCaExpiring", "ca", 29 * DAY, True), ("CertCaExpiring", "ca", 30 * DAY, False),
    ("CertCaExpiring", "server", 1 * DAY, False),  # a leaf is judged by its own window
    ("CertCaExpiringSoon", "ca", 8 * DAY, False), ("CertCaExpiringSoon", "ca", 6 * DAY, True),
    ("CertCaExpiring", "ca", 6 * DAY, False),  # the critical rule has it
    ("CertLeafNotRenewed", "server", 24 * HOUR, False),  # a fresh leaf lives 24 h: a days rule would always fire
    ("CertLeafNotRenewed", "client", 9 * HOUR, False), ("CertLeafNotRenewed", "client", 7 * HOUR, True),
    ("CertLeafNotRenewed", "server", 8 * HOUR, False), ("CertLeafNotRenewed", "ca", 1 * HOUR, False),
])
def test_cert_alert_thresholds(alert, kind, left, fires):
    assert cert_alert_fires(alert, kind, left) is fires


def test_a_ca_seen_by_every_identity_raises_one_alert():
    """Every service reports the same CA: one alert, not one per identity. Leaves are per identity."""
    ca = {(i, "ca"): 3 * DAY for i in ("console", "callstate", "agent")}
    assert cert_alerts("CertCaExpiringSoon", ca) == 1 and cert_alerts("CertCaExpiring", ca) == 0
    assert cert_alerts("CertCaExpiring", {k: 20 * DAY for k in ca}) == 1
    assert cert_alerts("CertLeafNotRenewed", {("console", "server"): HOUR, ("agent", "client"): HOUR}) == 2


def test_the_certificates_dashboard_colours_the_same_thresholds():
    steps = {p["title"]: [s["value"] for s in p["fieldConfig"]["defaults"]["thresholds"]["steps"]]
             for p in DASH["certificates"]["panels"] if "thresholds" in p.get("fieldConfig", {}).get("defaults", {})}
    ca = next(v for t, v in steps.items() if "CA" in t)
    leaf = next(v for t, v in steps.items() if "server and client" in t)
    assert ca == [None, 7 * DAY, int(CA_ROLL_BEFORE.total_seconds())]
    assert leaf == [None, int(LEAF_RENEW_BEFORE.total_seconds())]


def test_no_panel_filters_on_a_provider_or_claude_model():
    """A local model shows up with provider "other" and zero cost; nothing may hide it."""
    for f, title, expr in all_exprs():
        assert not re.search(r"anthropic|claude", expr, re.I), (f, title)
        assert not re.search(r"gen_ai_(provider_name|request_model|response_model)\s*(=|!=|=~|!~)", expr), (f, title)


def test_the_rules_alert_on_no_data_only_where_documented():
    """Policy (docs/ops/observability.md): only ServiceAbsent and CollectorDown fire on missing data; every ratio and
    rate rule is silent without traffic."""
    rules = {r["alert"]: r["expr"] for g in rule_groups() for r in g["rules"]}
    assert "absent" not in "".join(v for k, v in rules.items() if k not in ("ServiceAbsent", "CollectorDown"))
    assert rules["CollectorDown"].startswith("up{")
    for k in ("HttpServerErrorShare", "ToolErrorShare", "BuilderCacheReadShareLow"):
        assert " and " in rules[k] and re.search(r"increase\(|last_over_time\(", rules[k]), k  # a traffic floor keeps an idle system quiet


@pytest.mark.skipif(shutil.which("promtool") is None, reason="promtool not installed")
def test_promtool_accepts_the_rules():
    for f in RULE_FILES:
        subprocess.run(["promtool", "check", "rules", str(PROM / f)], check=True, timeout=30)


def test_compose_mounts_provisioning_and_dashboards_read_only():
    g = yaml.safe_load((ROOT / "deploy/compose.yaml").read_text())["services"]["grafana"]
    assert "./grafana/provisioning:/etc/grafana/provisioning:ro" in g["volumes"]
    # outside the grafana_data volume, so no mountpoint folder is left in it
    assert "./grafana/dashboards:/etc/grafana/dashboards:ro" in g["volumes"]


# --- Counting across short-lived processes ---------------------------------------------------------------------------
# Every pushed series belongs to one process (instance = its service.instance.id) and never resets. A livekit job
# process serves one call, so most worker series are born inside a window, and a series exists only after its first
# count. increase() measures from a series' first sample, so it drops that sample: a call fault (counted once per call)
# never shows. The count in a window is the series' last value minus its value before the window, zero for a series
# born in it. The baseline looks back before the window, so a scrape gap shorter than it counts nothing twice. Rules look
# back 24 hours (once a minute, cheap); panels look back 10 minutes (at every step), so a longer gap shows one spike.
BASELINE = {"rule": "24h", "panel": "10m"}
SEL = r'(?:\{(?:[^}"]|"[^"]*")*\})?'  # a selector's matchers; a quoted value may hold braces (a route template)
LIFETIME = re.compile(r"last_over_time\((?P<sel>[A-Za-z_:][A-Za-z0-9_:]*" + SEL + r")\[(?P<w>[^\]]+)\]\)"
                      r" - last_over_time\((?P=sel)\[(?P<lb>[^\]]+)\] offset (?P=w)\)"
                      r" or last_over_time\((?P=sel)\[(?P=w)\]\)")
# rate() and increase() stay for the long-lived processes' series and the collector's own counters, which reset when it
# restarts
RATE_OK = ("http_server_", "process_", "cpython_", "otelcol_")
RATE = re.compile(r"(?:rate|increase)\((?P<sel>[A-Za-z_:][A-Za-z0-9_:]*)" + SEL + r"\[[^\]]+\]\)")
COUNTER = re.compile(r"\b(?!process_thread_count\b)[A-Za-z_:][A-Za-z0-9_:]*_(?:total|bucket|sum|count)\b")  # threads: a gauge


def test_every_pushed_counter_is_counted_from_its_whole_life():
    for f, title, expr in all_exprs():
        assert not re.search(r"\b(?:irate|delta|idelta|resets)\(", expr), (f, title)
        for m in LIFETIME.finditer(expr):
            assert m.group("lb") == BASELINE["rule" if f in RULE_FILES else "panel"], (f, title)
        rest = LIFETIME.sub("L", expr)
        for m in RATE.finditer(rest):
            assert m.group("sel").startswith(RATE_OK), (f, title, m.group("sel"))
        rest = RATE.sub("R", rest)
        assert not COUNTER.search(rest), (f, title, COUNTER.search(rest).group())


def seconds(d: str) -> int:
    return int(d[:-1]) * {"s": 1, "m": 60, "h": 3600}[d[-1]]


def lifetime(series: dict, t: float, w: float, lb: float) -> float:
    """The LIFETIME expression over modelled series {id: [(time, value)]}. Ranges are left-open, as Prometheus 3 reads them."""
    total = 0
    for pts in series.values():
        cur = [v for ts, v in pts if t - w < ts <= t]
        if cur:
            base = [v for ts, v in pts if t - w - lb < ts <= t - w]
            total += cur[-1] - (base[-1] if base else 0)
    return total


def first_sample_delta(series: dict, t: float, w: float) -> float:
    """increase() without its extrapolation: last minus first sample of each series in the window."""
    return sum(c[-1] - c[0] for pts in series.values() if (c := [v for ts, v in pts if t - w < ts <= t]))


def process(born: float, counts: list[float], died: float | None = None, gap: tuple = ()) -> list:
    """Samples every 15 s from the first export after `born` (the first count) until a minute after it dies (the collector's
    metric_expiration), skipping a scrape gap."""
    out, t, end = [], born, (died + 60 if died is not None else born + 6 * 3600)
    while t <= end:
        if not (gap and gap[0] <= t < gap[1]):
            out.append((t, sum(1 for c in counts if c <= t)))
        t += 15
    return out


def rule(alert: str) -> tuple[str, int, int]:
    expr = next(r["expr"] for g in rule_groups() for r in g["rules"] if r["alert"] == alert)
    m = re.fullmatch(r"sum(?: by \([a-z_]+\) )?\((?P<life>.+)\) > 0", expr)
    assert m, expr
    life = LIFETIME.fullmatch(m.group("life"))
    assert life, expr
    return life.group("sel"), seconds(life.group("w")), seconds(life.group("lb"))


@pytest.mark.parametrize("alert,sel", [("CallFaults", "synapse_call_faults_total"),
                                       ("AssistantCapHits", "synapse_assistant_cap_hits_total")])
def test_a_single_count_in_a_new_process_fires(alert, sel):
    got, w, lb = rule(alert)
    assert got == sel
    T = 10 * 3600
    call = {"job-1": process(T - 300, [T - 300], died=T - 200)}  # a call's process: its one fault is its first sample
    assert lifetime(call, T, w, lb) == 1
    assert first_sample_delta(call, T, w) == 0  # what increase() saw: the alert could never fire


def test_old_counts_and_scrape_gaps_do_not_fire():
    _, w, lb = rule("CallFaults")
    T = 10 * 3600
    old = {"console": process(T - 7200, [T - 7200, T - 7100])}
    assert lifetime(old, T, w, lb) == 0
    gap = {"console": process(T - 7200, [T - 7200], gap=(T - w - 240, T - w + 60))}  # a 5 minute gap across the edge
    assert lifetime(gap, T, w, lb) == 0
    gone = {"job-1": process(T - 3 * 3600, [T - 3 * 3600], died=T - 3 * 3600 + 60)}
    assert lifetime(gone, T, w, lb) == 0


@pytest.mark.parametrize("alert", ["CallFaults", "AssistantCapHits"])
def test_a_long_outage_does_not_recount_a_long_lived_series(alert):
    """A collector or Prometheus outage of 30 minutes across the window's start: the baseline must still find the value."""
    _, w, lb = rule(alert)
    T = 10 * 3600
    old = {"studio-assistant": process(T - 7200, [T - 7200], gap=(T - w - 1500, T - w + 300))}
    assert lifetime(old, T, w, lb) == 0


def test_tiled_windows_add_up_to_every_count():
    """Back to back windows (a panel's steps) count every event exactly once, whatever the processes do."""
    _, _, lb = rule("CallFaults")
    w, start = 60, 3600
    procs = {"console": process(start - 600, [start + 5, start + 500, start + 1700]),
             "job-1": process(start + 100, [start + 100, start + 130], died=start + 400),
             "job-2": process(start + 900, [start + 900], died=start + 905, gap=(start + 940, start + 1000)),
             "job-3": process(start + 1500, [start + 1500, start + 1515, start + 1600], died=start + 1650)}
    events = 3 + 2 + 1 + 3
    assert sum(lifetime(procs, start + k * w, w, lb) for k in range(1, 3600 // w + 1)) == events
    assert sum(first_sample_delta(procs, start + k * w, w) for k in range(1, 3600 // w + 1)) < events


def test_service_absent_reads_the_heartbeat_while_the_collector_is_scraped():
    """A stopped service's last series expire a minute after its last export (collector metric_expiration); the rule fires
    a minute later. While the collector itself is down CollectorDown speaks and ServiceAbsent stays quiet. A service seen
    in the last 24 hours keeps the alert until it is back: a one hour lookback resolved it while still down."""
    r = next(r for g in rule_groups() for r in g["rules"] if r["alert"] == "ServiceAbsent")
    assert re.fullmatch(r'group by \(job\) \(last_over_time\(process_memory_usage_bytes\[24h\]\)\)'
                        r' unless group by \(job\) \(process_memory_usage_bytes\)'
                        r' and on \(\) up\{job="otel-collector"\} == 1', r["expr"]), r["expr"]
    assert r["for"] == "1m"
    collector = yaml.safe_load((ROOT / "deploy/otel/collector.yaml").read_text())
    assert collector["exporters"]["prometheus"]["metric_expiration"] == "1m"


def test_builder_cache_share_fires_with_no_cache_hits():
    """A cache read series exists only after a hit (otel.genai records it only when non-zero): zero hits is the worst case."""
    r = next(r for g in rule_groups() for r in g["rules"] if r["alert"] == "BuilderCacheReadShareLow")["expr"]
    assert re.fullmatch(r"\(sum\(L\) or vector\(0\)\) / sum\(L\) < 0\.2 and sum\(L\) > 0", LIFETIME.sub("L", r)), r
    [panel] = [p for p in DASH["builder-assistant"]["panels"] if "cache read share" in p["title"].lower()]
    assert "or vector(0)" in panel["targets"][0]["expr"]


FAILED_TOOL = set(tracing._SHAPE["synapse.tool.outcome"].pattern.split("|")) - {"ok", "success", "refused"}


def test_tool_error_share_counts_every_failure_outcome():
    assert FAILED_TOOL == {"error", "unavailable", "unknown"}
    rules = {r["alert"]: r["expr"] for g in rule_groups() for r in g["rules"]}
    [panel] = [p for p in DASH["calls-and-flows"]["panels"] if "error share" in p["title"].lower()]
    for expr in (rules["ToolErrorShare"], panel["targets"][0]["expr"]):
        outcomes = [set(v.split("|")) for lb, op, v in matchers(expr) if lb == "synapse_tool_outcome"]
        assert outcomes and all(o == FAILED_TOOL for o in outcomes), expr


def test_refused_tools_count_flow_step_refusals_by_reason():
    """A flow step's refusal (tool.refused) carries no latency, so only the moments see it."""
    [panel] = [p for p in DASH["guardrails-and-humans"]["panels"] if "refused" in p["title"].lower()]
    expr = panel["targets"][0]["expr"]
    assert 'synapse_moment=~"tool.call|tool.refused"' in expr and 'synapse_tool_outcome="refused"' in expr
    assert expr.startswith("sum by (synapse_tool_reason)")


def targets():
    for stem, d in DASH.items():
        for p in d["panels"]:
            for t in p.get("targets", []):
                yield stem, p, t


def test_exemplars_sit_on_bucket_and_counter_queries():
    """OpenMetrics carries a histogram's exemplars on its _bucket lines only: a _count panel shows no dots."""
    for stem, p, t in targets():
        names, _ = parse(t["expr"])
        if t.get("exemplar"):
            assert all(n.endswith(("_bucket", "_total")) for n in names), (stem, p["title"])
        if names & {"http_server_request_duration_seconds_bucket", "synapse_call_duration_seconds_bucket",
                    "synapse_tool_duration_seconds_bucket"}:
            assert t.get("exemplar") is True, (stem, p["title"])


def test_platform_health_lists_firing_alerts():
    assert any(t["expr"] == 'ALERTS{alertstate="firing"}' and p["type"] == "table"
               for _, p, t in targets() if _ == "platform-health")


def test_token_panels_never_add_cache_tokens_to_input():
    """cache_read and cache_creation are subsets of input: a sum over every type counts them twice."""
    for stem, p, t in targets():
        if "gen_ai_client_token_usage_sum" not in t["expr"]:
            continue
        if "by (gen_ai_token_type)" in t["expr"]:
            assert "subsets of input" in p.get("description", ""), (stem, p["title"])
            assert p.get("fieldConfig", {}).get("defaults", {}).get("custom", {}).get("stacking", {}).get("mode", "none") == "none"
        else:
            types = {v for lb, _, v in matchers(t["expr"]) if lb == "gen_ai_token_type"}
            assert types and types <= {"input", "output", "cache_read", "input|output"}, (stem, p["title"])


def test_processes_are_counted_once_each():
    """process_cpu_time has two cpu.mode series per process; memory has one."""
    [p] = [p for p in DASH["platform-health"]["panels"] if p["title"].startswith("Processes sending metrics")]
    assert p["targets"][0]["expr"] == "count by (job) (process_memory_usage_bytes)"


def test_range_totals_are_instant_and_counts_tile():
    """[$__range] is a total: an instant query, never a time series. [$__interval] counts tile only with a 1 minute floor."""
    for stem, p, t in targets():
        if "$__range" in t["expr"]:
            assert t.get("instant") is True and p["type"] != "timeseries", (stem, p["title"])
        if "[$__interval]" in t["expr"]:
            assert p.get("interval") == "1m", (stem, p["title"])
        assert "$__rate_interval" not in RATE.sub("R", t["expr"]), (stem, p["title"])


def test_upstream_errors_count_a_5xx_once():
    [p] = [p for p in DASH["platform-health"]["panels"] if p["title"].startswith("Upstream client errors")]
    a, b = (t["expr"] for t in p["targets"])
    assert 'error_type!=""' in a and 'http_response_status_code!~"5.."' in a and 'http_response_status_code=~"5.."' in b


def test_collector_refusals_and_tool_rounds_have_panels():
    exprs = " ".join(t["expr"] for _, _, t in targets())
    assert "otelcol_receiver_refused_metric_points" in exprs
    assert "otelcol_exporter_send_failed_metric_points" in exprs
    assert "synapse_assistant_tool_rounds_bucket" in " ".join(t["expr"] for s, _, t in targets() if s == "builder-assistant")


def test_texts_are_current_and_sentences_start_upper_case():
    """The split token series exist on this base (otel.genai); no text may say they arrive later."""
    texts = [p.get("description", "") + " " + p.get("options", {}).get("content", "") for d in DASH.values() for p in d["panels"]]
    for text in texts + [(ROOT / "docs/ops/observability.md").read_text()]:
        assert "cache-stability change" not in text
    for text in texts:
        assert not re.search(r"\. [a-z]", text), text


def test_the_leaves_no_process_reports_are_named_with_their_check():
    """synapse.cert.expiry comes from otel.setup, so only a process that sends metrics has a series: the services compose.otel.yaml names,
    and the mcp-apps services, which take the address themselves. Every other holder of a live leaf (a TLS proxy, the collector, tts,
    Langfuse and its stores, the Postgres servers, the demo customer) is named in the doc and the panel, with the check that covers it."""
    otel_on = set(yaml.safe_load((ROOT / "deploy/compose.otel.yaml").read_text())["services"])
    otel_on |= {n for n, d in yaml.safe_load((ROOT / "deploy/compose.mcp-apps.yaml").read_text())["services"].items()
                if "OTEL_EXPORTER_OTLP_ENDPOINT" in (d.get("environment") or {})}
    blind = set()
    for f in ("compose.mtls.yaml", "compose.demo-mtls.yaml"):
        for n, d in yaml.safe_load((ROOT / "deploy" / f).read_text())["services"].items():
            if n not in otel_on and any("/live/" in str(v) for v in d.get("volumes") or []):
                blind.add(n)
    assert {"grafana-tls", "otel-collector"} <= blind
    doc = (ROOT / "docs/ops/observability.md").read_text()
    section = doc[doc.index("**Certificates without a series.**"):]
    section = section[:section.index("\n\n")]
    assert "synapse doctor pki.leaves" in section
    for n in blind:
        assert f"`{n}`" in section or (n.startswith("langfuse-") and "`langfuse-*`" in section), n
    [panel] = [p for p in DASH["certificates"]["panels"] if p["type"] == "text"]
    text = panel["options"]["content"]
    assert "grafana-server" in text and "otel-collector-client" in text and "synapse doctor pki.leaves" in text


LT = DASH.get("latency-and-throughput", {})  # .get: an emptied dashboards folder must still collect (test_scan_canary)


def test_variables_read_known_series_and_allow_listed_labels():
    known = series_from_code()
    allowed = {k.replace(".", "_") for k in otel.METRIC_KEYS | set(otel.DOMAIN_KEYS)}
    for stem, d in DASH.items():
        for v in d["templating"]["list"]:
            m = re.fullmatch(r"label_values\(([a-z_]+), ([a-z_]+)\)", v["query"]["query"])
            assert m and m.group(1) in known and m.group(2) in allowed, (stem, v["name"])
            assert v["datasource"] == {"type": "prometheus", "uid": "prom"} and v["allValue"] == ".*", (stem, v["name"])
    assert [v["name"] for v in LT["templating"]["list"]] == ["agent", "class"]
    used = " ".join(t["expr"] for p in LT["panels"] for t in p.get("targets", []))
    assert 'gen_ai_agent_name=~"$agent"' in used and 'synapse_turn_class=~"$class"' in used


def test_latency_dashboard_rows_descriptions_units_and_the_ceiling():
    """Rows in order and open (a collapsed row nests its panels where these checks miss them); every panel says the question it
    answers; seconds panels carry their unit; dead air is coloured at the 2.5 s ceiling and at 4 s."""
    rows = [p for p in LT["panels"] if p["type"] == "row"]
    assert [r["title"] for r in rows] == ["Latency", "Stages", "Hand-off", "Throughput", "Saturation", "Reliability"]
    assert all(r["collapsed"] is False and r["panels"] == [] for r in rows)
    for p in LT["panels"]:
        if p["type"] == "row":
            continue
        first = p["description"].split(". ")[0]
        assert "?" in first, (p["title"], first)
        exprs = " ".join(t["expr"] for t in p["targets"])
        if "_seconds_bucket" in exprs and "histogram_quantile" in exprs:
            assert p["fieldConfig"]["defaults"].get("unit") == "s", p["title"]
    dead = [p for p in LT["panels"] if p["title"].startswith(("Dead air per turn", "Longest dead air", "Turn latency"))]
    assert len(dead) == 3
    for p in dead:
        steps = p["fieldConfig"]["defaults"]["thresholds"]["steps"]
        assert [(s["color"], s["value"]) for s in steps] == [("green", None), ("#EAB839", 2.5), ("red", 4)], p["title"]
        assert "2.5" in p["description"] or p["title"].startswith(("Longest", "Turn latency"))


def test_the_turn_histograms_have_the_edges_the_shares_read():
    assert {2, 2.5, 4} <= set(otel.TURN_BUCKETS) and otel.TURN_BUCKETS[0] == 0.05 and otel.TURN_BUCKETS[-1] == 10
    [p] = [p for p in LT["panels"] if p["title"].startswith("Share of turns with dead air")]
    assert [{v for lb, _, v in matchers(t["expr"]) if lb == "le"} for t in p["targets"]] == [{"2|2.0"}, {"4|4.0"}]
