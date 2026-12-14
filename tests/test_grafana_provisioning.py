"""Grafana provisioning, the six dashboards and the Prometheus rules are code: every query names a series the code can emit,
only allow-listed labels, no ids, no credentials. promtool is not on the build host, so the rules are checked here."""
import json
import re
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from synapse import otel
from synapse.pki.spec import CA_ROLL_BEFORE, LEAF_RENEW_BEFORE

ROOT = Path(__file__).resolve().parents[1]
GRAFANA = ROOT / "deploy" / "grafana"
PROM = ROOT / "deploy" / "prometheus"
DASH = {p.stem: json.loads(p.read_text()) for p in sorted((GRAFANA / "dashboards").glob("*.json"))}
STEMS = {"platform-health", "calls-and-flows", "builder-assistant", "guardrails-and-humans", "cost", "certificates"}
RULE_FILES = ("rules.yml", "rules.assistant.yml")  # the Builder alerts sit apart so Task 8's names reconcile in one file
ASSISTANT_ONLY_FILES = ("builder-assistant.json", "rules.assistant.yml")

# livekit-agents' own histograms in seconds (otel_metrics.py), without the _seconds suffix: each name is checked against the installed source below
LIVEKIT_SERIES = {
    "lk_agents_turn_e2e_latency": "lk.agents.turn.e2e_latency",
    "lk_agents_turn_llm_ttft": "lk.agents.turn.llm_ttft",
    "lk_agents_turn_tts_ttfb": "lk.agents.turn.tts_ttfb",
}
# Task 8 (branch obs-asst) fixes these names in the plan; the code is not on this branch yet
PENDING_TASK8 = {"synapse_assistant_turns_total", "synapse_assistant_cap_hits_total", "synapse_assistant_counted_tokens"}
COLLECTOR_SELF = {"up", "scrape_samples_scraped", "scrape_duration_seconds"}
KEYWORDS = {"and", "or", "unless", "by", "without", "on", "ignoring", "group_left", "group_right", "bool", "offset"}
FORBIDDEN_LABEL = re.compile(r"call_id|session|customer|room|user|admin|trace_id|otel_scope_name|.+_id$")
UNIT = {"s": "_seconds", "By": "_bytes"}


def series_from_code() -> set[str]:
    """Every Prometheus series the code can emit, from the instrument creation and the count/observe call sites."""
    found = {}  # otel name -> (kind, unit)
    for f in (ROOT / "synapse").rglob("*.py"):
        text = f.read_text()
        for m in re.finditer(r'\b(?:otel\.)?(count|observe)\(\s*(?:__name__|scope),\s*"([a-z][a-z0-9_.]*)"', text):
            u = re.search(r'unit="([^"]*)"', text[m.end():m.end() + 500])
            found[m.group(2)] = ("counter" if m.group(1) == "count" else "histogram", u.group(1) if u else "")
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
    e = re.sub(r'"[^"]*"', '""', expr)
    labels = set(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:=~|!~|!=|=)", " ".join(re.findall(r"\{([^}]*)\}", e))))
    for g in re.findall(r"\b(?:by|without)\s*\(([^)]*)\)", e):
        labels |= {x.strip() for x in g.split(",") if x.strip()}
    e = re.sub(r"\{[^}]*\}|\[[^\]]*\]|\b(?:by|without|on|ignoring|group_left|group_right)\s*\([^)]*\)", " ", e)
    e = re.sub(r"\b\d[\w.]*", " ", e)  # numbers, 1e6 and 0.95 too
    names = {t for t in re.findall(r"[A-Za-z_:][A-Za-z0-9_:]*(?!\w)(?!\s*\()", e)} - KEYWORDS
    return names, labels


def test_six_dashboards_load_as_json_with_stable_uids_and_prom_datasource():
    assert set(DASH) == STEMS
    for stem, d in DASH.items():
        assert d["uid"] == f"synapse-{stem}" and d["title"], stem
        assert d["panels"], stem
        for p in d["panels"]:
            assert p["title"], (stem, p)
            if p["type"] != "text":
                assert p["datasource"] == {"type": "prometheus", "uid": "prom"}, (stem, p["title"])
                for t in p["targets"]:
                    assert t["datasource"] == {"type": "prometheus", "uid": "prom"}, (stem, p["title"])


def test_every_promql_metric_name_is_a_known_series():
    known = series_from_code() | {b + "_seconds" + s for b in LIVEKIT_SERIES for s in ("_bucket", "_sum", "_count")} | COLLECTOR_SELF
    pending = {p + s for p in PENDING_TASK8 for s in ("", "_bucket", "_sum", "_count")}
    for f, title, expr in all_exprs():
        names, _ = parse(expr)
        assert names, (f, title)
        for n in names:
            assert n in known or (n in pending and f in ASSISTANT_ONLY_FILES), f"{f}: {title}: dangling series {n}"


def test_the_code_scan_finds_the_series_the_dashboards_lean_on():
    code = series_from_code()
    for n in ("synapse_moments_total", "synapse_tool_duration_seconds_bucket", "synapse_cost_total", "synapse_cert_expiry_seconds",
              "synapse_call_events_total", "synapse_call_duration_seconds_count", "synapse_budget_refusals_total",
              "synapse_escalation_to_human_total", "synapse_call_faults_total", "synapse_observer_readings_total",
              "gen_ai_client_token_usage_sum", "http_server_request_duration_seconds_bucket", "process_memory_usage_bytes",
              "process_cpu_time_seconds_total", "synapse_assistant_soft_limit_total"):
        assert n in code, n


def test_livekit_series_exist_in_the_installed_source():
    src = next((ROOT / ".venv/lib").glob("python*/site-packages/livekit/agents/telemetry/otel_metrics.py")).read_text()
    for prom, otel_name in LIVEKIT_SERIES.items():
        assert f'"{otel_name}"' in src, otel_name
        assert prom.startswith(otel_name.replace(".", "_")), prom


def test_assistant_names_stay_in_the_assistant_files():
    for stem in STEMS - {"builder-assistant"}:
        text = (GRAFANA / "dashboards" / f"{stem}.json").read_text()
        assert "synapse_assistant" not in text, stem
    assert "synapse_assistant" not in (PROM / "rules.yml").read_text()


def test_no_query_matches_on_an_id_shaped_label_and_every_label_is_allow_listed():
    allowed = {k.replace(".", "_") for k in otel.METRIC_KEYS | set(otel.DOMAIN_KEYS)} | {"job", "instance", "le"}
    for f, title, expr in all_exprs():
        _, labels = parse(expr)
        for lb in labels:
            assert not FORBIDDEN_LABEL.fullmatch(lb), (f, title, lb)
            assert lb in allowed, (f, title, lb)


def test_no_credentials_or_urls_with_userinfo_anywhere_under_deploy_grafana():
    for p in GRAFANA.rglob("*"):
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
    assert prov[0]["foldersFromFilesStructure"] is False and o["path"] == "/var/lib/grafana/dashboards"
    assert all(d["editable"] is False for d in DASH.values())


def test_exemplar_link_goes_to_langfuse_by_trace_id():
    ds = yaml.safe_load((GRAFANA / "provisioning/datasources/prometheus.yaml").read_text())["datasources"]
    assert len(ds) == 1 and ds[0]["uid"] == "prom" and ds[0]["type"] == "prometheus" and ds[0]["isDefault"] is True
    assert ds[0]["url"] == "http://prometheus:9090" and ds[0]["editable"] is False
    assert ds[0]["jsonData"]["manageAlerts"] is False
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


def cert_alert_fires(alert: str, kind: str, seconds_left: float) -> bool:
    """Evaluates a certificate rule of the form `synapse_cert_expiry_seconds{synapse_cert_kind<op>"<kinds>"} < <seconds>`."""
    expr = next(r["expr"] for g in rule_groups() for r in g["rules"] if r["alert"] == alert)
    m = re.fullmatch(r'synapse_cert_expiry_seconds\{synapse_cert_kind(=~?)"([^"]+)"\}\s*<\s*(\d+)', expr)
    assert m, expr
    return re.fullmatch(m.group(2), kind) is not None and seconds_left < int(m.group(3))


DAY, HOUR = 86400, 3600


def test_cert_alerts_use_the_pki_windows():
    assert CA_ROLL_BEFORE == timedelta(days=30) and LEAF_RENEW_BEFORE == timedelta(hours=8)
    ca, leaf = int(CA_ROLL_BEFORE.total_seconds()), int(LEAF_RENEW_BEFORE.total_seconds())
    exprs = {r["alert"]: r for g in rule_groups() for r in g["rules"]}
    assert exprs["CertCaExpiring"]["expr"].endswith(f"< {ca}") and exprs["CertCaExpiring"]["labels"]["severity"] == "warning"
    assert exprs["CertCaExpiringSoon"]["expr"].endswith(f"< {7 * DAY}") and exprs["CertCaExpiringSoon"]["labels"]["severity"] == "critical"
    assert exprs["CertLeafNotRenewed"]["expr"].endswith(f"< {leaf}") and exprs["CertLeafNotRenewed"]["labels"]["severity"] == "critical"


@pytest.mark.parametrize("alert,kind,left,fires", [
    ("CertCaExpiring", "ca", 31 * DAY, False), ("CertCaExpiring", "ca", 29 * DAY, True), ("CertCaExpiring", "ca", 30 * DAY, False),
    ("CertCaExpiring", "server", 1 * DAY, False),  # a leaf is judged by its own window
    ("CertCaExpiringSoon", "ca", 8 * DAY, False), ("CertCaExpiringSoon", "ca", 6 * DAY, True),
    ("CertLeafNotRenewed", "server", 24 * HOUR, False),  # a fresh leaf lives 24 h: a days rule would always fire
    ("CertLeafNotRenewed", "client", 9 * HOUR, False), ("CertLeafNotRenewed", "client", 7 * HOUR, True),
    ("CertLeafNotRenewed", "server", 8 * HOUR, False), ("CertLeafNotRenewed", "ca", 1 * HOUR, False),
])
def test_cert_alert_thresholds(alert, kind, left, fires):
    assert cert_alert_fires(alert, kind, left) is fires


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
        assert " and " in rules[k] and "increase(" in rules[k], k  # a traffic floor keeps an idle system quiet


@pytest.mark.skipif(shutil.which("promtool") is None, reason="promtool not installed")
def test_promtool_accepts_the_rules():
    for f in RULE_FILES:
        subprocess.run(["promtool", "check", "rules", str(PROM / f)], check=True, timeout=30)


def test_compose_mounts_provisioning_and_dashboards_read_only():
    g = yaml.safe_load((ROOT / "deploy/compose.yaml").read_text())["services"]["grafana"]
    assert "./grafana/provisioning:/etc/grafana/provisioning:ro" in g["volumes"]
    assert "./grafana/dashboards:/var/lib/grafana/dashboards:ro" in g["volumes"]
