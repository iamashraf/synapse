"""Under STACK_MTLS=1 every service-to-service hop in the merged base+overlay is TLS, or sits on an explicit, justified allow-list.
Parses the two compose files and runs nothing."""
import re
from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
PLAIN = re.compile(r"\b(http|ws|redis|tcp|amqp|mqtt|ftp)://([^\s'\"),;]*)")
LOOPBACK = ("127.0.0.1", "localhost", "[::1]")


def merge(a, b):
    """Compose's rule for the keys read here: maps merge, anything else (command, healthcheck test) is replaced; ports append."""
    if isinstance(a, dict) and isinstance(b, dict):
        return {k: merge(a[k], b[k]) if k in a and k in b else b[k] if k in b else a[k] for k in {**a, **b}}
    return b


def _defaults(node):
    """Compose's rule for ${VAR-default} and ${VAR:-default} with VAR unset: the default is the value."""
    if isinstance(node, dict):
        return {k: _defaults(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_defaults(v) for v in node]
    return re.sub(r"\$\{[A-Za-z_]+:?-([^}]*)\}", r"\1", node) if isinstance(node, str) else node


def merged(overlay: Path = DEPLOY / "compose.mtls.yaml") -> dict:
    base = yaml.safe_load((DEPLOY / "compose.yaml").read_text())["services"]
    over = yaml.safe_load(overlay.read_text())["services"]
    out = merge(base, over)
    for name, d in over.items():
        if "ports" in d:
            out[name]["ports"] = base.get(name, {}).get("ports", []) + d["ports"]
    return _defaults(out)


def endpoints(services: dict) -> list[tuple[str, str, str]]:
    """(service, kind, text) for every place a service names another: env values, command words, health check words, published ports."""
    out = []
    for name, d in services.items():
        out += [(name, f"env {k}", str(v)) for k, v in (d.get("environment") or {}).items()]
        out += [(name, "command", w) for w in (d.get("command") or [])]
        out += [(name, "healthcheck", w) for w in (d.get("healthcheck") or {}).get("test", [])]
        out += [(name, "port", str(p)) for p in d.get("ports", [])]
    return out


# Each entry: (service, kind, substring, reason). A plain endpoint is accepted only here, with a reason that says why.
ALLOWED = [
    ("*", "healthcheck", "127.0.0.1", "a health check runs inside the container against its own listener: no network hop"),
    ("langfuse-worker", "healthcheck", "hostname()", "the worker's health server listens on the container's own address (same container, no hop)"),
    ("livekit-tls", "command", "127.0.0.1:7880", "the TLS proxy and LiveKit share one network namespace; 7880 is loopback and unpublished"),
    ("console", "port", "8900", "the staff console's own browser listener, loopback-published; not a service-to-service hop (HTTPS at console.localhost:8943 is the opt-in compose.console-tls.yaml)"),
    ("livekit", "port", "9981", "LiveKit media over TCP: DTLS-SRTP by protocol, loopback-published"),
    ("livekit", "port", "9982", "LiveKit media over UDP: DTLS-SRTP by protocol, loopback-published"),
    ("langfuse-tls", "command", "127.0.0.1:3001", "the TLS proxy and Next.js share one network namespace; 3001 is loopback and unpublished"),
    ("grafana-tls", "command", "127.0.0.1:3001", "the TLS proxy and Grafana share one network namespace; 3001 is loopback and unpublished"),
]
TLS_PORTS = {"callstate": "8800", "livekit": "9980", "langfuse-web": "3000", "grafana": "3301"}


# Hops that stay plain because they sit on an internal network with no outbound route and no published port. Each is named in a
# config file (not a compose value), so the scan above cannot see it: test_the_plain_metrics_hops_are_the_ones_listed checks them.
OFFLINE_HOPS = [
    ("grafana", "prometheus:9090", "offline network, no TLS in Prometheus; the metrics network is internal and Prometheus publishes nothing"),
    ("prometheus", "otel-collector:8889", "internal offline and metrics networks, not published, same exception as the OTLP hop; allow-listed labels only"),
    ("prometheus", "otel-collector:8888", "the collector's own counters on the internal offline and metrics networks, not published; no service data"),
    ("studio-assistant", "otel-collector:4319", "the collector's traces receiver (compose.otel.yaml), internal offline network, not published; "
     "it requires the bearer token only the assistant and the collector mount, Builder chat spans carry ids and counts only, "
     "and the collector, not the assistant, holds the Langfuse key"),
]


def violations(services: dict, allowed=ALLOWED) -> tuple[list, set]:
    bad, used = [], set()

    def ok(name, kind, text):
        for i, (s, k, sub, why) in enumerate(allowed):
            if s in ("*", name) and k == kind.split()[0] and sub in text:
                used.add(i)
                return True
        return False

    for name, kind, text in endpoints(services):
        if kind == "port":
            host_port = text.split(":")
            if not text.startswith("127.0.0.1:"):
                bad.append((name, kind, text))
            elif TLS_PORTS.get(name) != host_port[1] and not ok(name, kind, text):
                bad.append((name, kind, text))
            continue
        for m in PLAIN.finditer(text):
            if not ok(name, kind, m.group(0) + text[m.end():]):
                bad.append((name, kind, text))
        if kind == "command" and re.fullmatch(r"[\w.-]+:\d+", text) and not ok(name, kind, text):
            bad.append((name, kind, text))
    return bad, used


def test_no_plain_url_in_the_merged_stack_outside_the_allow_list():
    bad, _ = violations(merged())
    assert not bad, bad


def test_the_plain_metrics_hops_are_the_ones_listed():
    scrape = yaml.safe_load((DEPLOY / "prometheus" / "prometheus.yml").read_text())["scrape_configs"]
    targets = {t for c in scrape for sc in c["static_configs"] for t in sc["targets"]}
    assert targets == {"otel-collector:8889", "otel-collector:8888"} == {t for s, t, _ in OFFLINE_HOPS if s == "prometheus"}
    assert all(len(why.split()) >= 5 for *_, why in OFFLINE_HOPS)
    base = yaml.safe_load((DEPLOY / "compose.yaml").read_text())
    assert base["networks"]["metrics"]["internal"] is True
    for name in ("prometheus", "grafana"):
        assert base["services"][name]["networks"] == ["metrics"], name
    assert "ports" not in base["services"]["prometheus"]


def test_builder_spans_ride_the_plain_otlp_hop_and_the_collector_reaches_langfuse_over_mtls():
    otel = yaml.safe_load((DEPLOY / "compose.otel.yaml").read_text())["services"]
    assert otel["studio-assistant"]["environment"]["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] == "http://" + next(
        t for s, t, _ in OFFLINE_HOPS if s == "studio-assistant") + "/v1/traces"
    c = merged()["otel-collector"]
    env = c["environment"]
    assert env["LANGFUSE_HOST"] == "https://langfuse-web:3443"
    assert {k: env[k] for k in ("LANGFUSE_TLS_CA_FILE", "LANGFUSE_TLS_CERT_FILE", "LANGFUSE_TLS_KEY_FILE")} == {
        "LANGFUSE_TLS_CA_FILE": "/run/synapse/tls/client/ca.crt", "LANGFUSE_TLS_CERT_FILE": "/run/synapse/tls/client/tls.crt",
        "LANGFUSE_TLS_KEY_FILE": "/run/synapse/tls/client/tls.key"}
    over = yaml.safe_load((DEPLOY / "compose.mtls.yaml").read_text())["services"]["otel-collector"]
    assert over["volumes"] == ["${SYNAPSE_PKI_DIR:-../.pki}/live/otel-collector-client:/run/synapse/tls/client:ro"]


def reasons_ok(allowed):
    return all(len(why.split()) >= 5 for *_, why in allowed)


def test_every_allow_list_entry_has_a_reason_and_is_used():
    assert reasons_ok(ALLOWED)
    _, used = violations(merged())
    assert used == set(range(len(ALLOWED))), [ALLOWED[i] for i in set(range(len(ALLOWED))) - used]


def test_mutant_allow_list_entry_without_reason_is_caught():
    assert not reasons_ok(ALLOWED + [("agent", "env", "http://", "")])


def test_the_scan_flags_the_plain_default_stack():
    base = yaml.safe_load((DEPLOY / "compose.yaml").read_text())["services"]
    assert violations(base)[0], "the scan must flag the plain default stack, or it checks nothing"


@pytest.mark.parametrize("service,key,plain", [
    ("agent", "LANGFUSE_HOST", "http://langfuse-web:3000"),
    ("agent", "STT_URL", "http://host.containers.internal:8711/v1"),
    ("memory", "LANGFUSE_HOST", "http://langfuse-web:3000"),
    ("otel-collector", "LANGFUSE_HOST", "http://langfuse-web:3000"),
    ("langfuse-web", "CLICKHOUSE_URL", "http://langfuse-clickhouse:8123"),
    ("langfuse-worker", "LANGFUSE_S3_EVENT_UPLOAD_ENDPOINT", "http://langfuse-minio:9000"),
])
def test_mutant_a_hop_reverted_to_http_fails(service, key, plain):
    s = merged()
    s[service]["environment"][key] = plain
    assert violations(s)[0] == [(service, f"env {key}", plain)]


def test_mutant_a_store_port_reopened_in_plain_fails():
    s = merged()
    c = s["langfuse-redis"]["command"]
    s["langfuse-redis"]["command"] = [*c[:2], c[2].replace("--tls-auth-clients yes", "")]
    assert not _redis_mutual_only(s)



def _redis_mutual_only(s):
    c = s["langfuse-redis"]["command"]
    if c[:2] == ["sh", "-c"]:
        c = c[2].split("exec redis-server", 1)[1].split()
    return c[c.index("--port") + 1] == "0" and "--tls-port" in c and c[c.index("--tls-auth-clients") + 1] == "yes" if "--tls-auth-clients" in c else False


def test_langfuse_stores_are_tls_only():
    s = merged()
    assert _redis_mutual_only(s)
    for svc in ("langfuse-web", "langfuse-worker"):
        e = s[svc]["environment"]
        assert e["REDIS_TLS_ENABLED"] == "true" and e["REDIS_TLS_CERT_PATH"] and e["REDIS_TLS_KEY_PATH"]
        assert "DATABASE_URL" not in e and "sslmode=require" in e["DATABASE_ARGS"] and "sslaccept=strict" in e["DATABASE_ARGS"]
        assert "secure=true" in e["CLICKHOUSE_MIGRATION_URL"] and "skip_verify" not in e["CLICKHOUSE_MIGRATION_URL"]
        assert e["CLICKHOUSE_URL"].startswith("https://") and e["SSL_CERT_FILE"] and e["NODE_EXTRA_CA_CERTS"]
    hba = (DEPLOY / "langfuse-pg_hba.conf").read_text()
    assert re.findall(r"^(host\w*)\s", hba, re.M) == ["hostssl"]  # TLS only over TCP; "host" and "hostnossl" lines would allow plain
    pg = " ".join(s["langfuse-postgres"]["command"])
    assert "ssl=on" in pg and "hba_file=/etc/synapse/pg_hba.conf" in pg
    xml = (DEPLOY / "langfuse-clickhouse-tls.xml").read_text()
    for plain in ("http_port", "tcp_port", "mysql_port", "postgresql_port", "interserver_http_port"):
        assert f'<{plain} remove="1"/>' in xml
    assert "<https_port>8443" in xml and "<tcp_port_secure>9440" in xml
    assert "--certs-dir" in " ".join(s["langfuse-minio"]["command"])
    assert s["langfuse-clickhouse"]["environment"]["CLICKHOUSE_DB"] == ""


def test_langfuse_otlp_listener_requires_a_client_certificate_for_the_seven_callers():
    s = merged()
    cmd = s["langfuse-tls"]["command"]
    assert cmd[cmd.index("--listen-mtls") + 1].endswith(":agent,callstate,memory,knowledge,observer,mcp,otel-collector")
    assert s["langfuse-tls"]["network_mode"] == "service:langfuse-web"
    for name in ("agent", "callstate", "memory", "observer", "knowledge"):
        assert s[name]["environment"]["LANGFUSE_HOST"] == "https://langfuse-web:3443" and s[name]["environment"]["TLS_CLIENT_DIR"]
    assert s["langfuse-web"]["environment"]["HOSTNAME"] == "127.0.0.1"


def test_whisper_is_started_as_the_mtls_server_under_the_flag():
    text = (DEPLOY.parent / "scripts" / "stack.sh").read_text()
    assert 'synapse.tls.serve_stt --folder "$live_pki/stt-server"' in text
    assert merged()["agent"]["environment"]["STT_URL"].startswith("https://host.containers.internal:8711")


def _tts_probe_has_its_client_cert_ro(s: dict) -> bool:
    """The tts healthcheck probe reads TLS_CLIENT_DIR; the folder must be the tts client identity, mounted read-only (never a CA key)."""
    t = s["tts"]
    target = t["environment"].get("TLS_CLIENT_DIR")
    mounts = [v for v in t.get("volumes", []) if target and v.rsplit(":", 2)[1] == target]
    return ("synapse.tls.probe" in t["healthcheck"]["test"] and len(mounts) == 1
            and mounts[0].endswith("/live/tts-client:/run/synapse/tls/client:ro") and not any("ca.key" in v or "/ca/" in v for v in t["volumes"]))


def test_tts_probe_has_a_read_only_client_folder_and_every_overlay_folder_is_ro():
    s = merged(DEPLOY / "compose.mtls.yaml")
    assert _tts_probe_has_its_client_cert_ro(s)
    for name, d in s.items():
        assert all(v.endswith(":ro") for v in d.get("volumes", []) if "/live/" in v), name


def test_mutant_tts_probe_client_folder_rw_missing_or_unset_fails():
    for mutate in (
        lambda t: t.update(volumes=[v.replace("tts-client:/run/synapse/tls/client:ro", "tts-client:/run/synapse/tls/client") for v in t["volumes"]]),
        lambda t: t.update(volumes=[v for v in t["volumes"] if "tts-client" not in v]),
        lambda t: t["environment"].pop("TLS_CLIENT_DIR"),
        lambda t: t["healthcheck"].update(test=["CMD", "curl", "-k", "https://127.0.0.1:8712/healthz"]),
    ):
        s = merged(DEPLOY / "compose.mtls.yaml")
        s["tts"] = {**s["tts"], "volumes": list(s["tts"]["volumes"]), "environment": dict(s["tts"]["environment"]), "healthcheck": dict(s["tts"]["healthcheck"])}
        mutate(s["tts"])
        assert not _tts_probe_has_its_client_cert_ro(s)


def test_staff_gateway_identity_matches_what_the_studio_checks(tmp_path):
    """The console's second certificate carries exactly the SPIFFE name the studio compares with; other peers' certificates do not match it."""
    from datetime import datetime, timezone

    from cryptography import x509

    from synapse.pki.local_ca import LocalCA
    from synapse.pki.spec import IDENTITIES
    from synapse.tls.identity import peer_identity

    ca = LocalCA.create(tmp_path / "ca", datetime.now(timezone.utc))
    def peer(name):
        c = x509.load_pem_x509_certificate(ca.issue(IDENTITIES[name], "client", datetime.now(timezone.utc)).cert_pem)
        san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        return {"subjectAltName": [("URI", u) for u in san.get_values_for_type(x509.UniformResourceIdentifier)]}
    assert peer_identity(peer("staff-gateway")) == "staff-gateway"
    for other in ("console", "agent", "ops", "studio"):
        assert peer_identity(peer(other)) != "staff-gateway"
    assert any(v.endswith("/live/staff-gateway-client:/run/synapse/tls/gateway:ro") for v in merged()["console"]["volumes"])


def _studio_client_dir_is_the_gateway_mount(console: dict) -> bool:
    d = console["environment"].get("STUDIO_CLIENT_TLS_DIR")
    return d is not None and any(str(v).endswith(f"/live/staff-gateway-client:{d}:ro") for v in console["volumes"])


def test_console_studio_url_is_https_under_the_overlay():
    assert merged()["console"]["environment"]["CONSOLE_STUDIO_URL"] == "https://studio:8804"


def test_console_studio_client_presents_the_gateway_identity():
    c = merged()["console"]
    assert c["environment"]["STUDIO_CLIENT_TLS_DIR"] == "/run/synapse/tls/gateway"
    assert _studio_client_dir_is_the_gateway_mount(c)


@pytest.mark.parametrize("env", [None, "/run/synapse/tls/client"])
def test_mutant_studio_client_dir_missing_or_console_client_fails(env):
    c = merged()["console"]
    c["environment"] = {k: v for k, v in c["environment"].items() if k != "STUDIO_CLIENT_TLS_DIR"}
    if env:
        c["environment"]["STUDIO_CLIENT_TLS_DIR"] = env
    assert not _studio_client_dir_is_the_gateway_mount(c)


def test_stt_curl_presents_a_client_certificate_and_the_ca_under_the_flag():
    text = (DEPLOY.parent / "scripts" / "stack.sh").read_text()
    body = text[text.index("stt_curl() {"):text.index("STT_MODEL=")]
    assert '--cacert "$live_pki/$id-client/ca.crt"' in body and '--cert "$live_pki/$id-client/tls.crt"' in body and '--key "$live_pki/$id-client/tls.key"' in body


def test_clickhouse_client_verifies_the_server_certificate():
    xml = (DEPLOY / "langfuse-clickhouse-tls.xml").read_text()
    client = xml[xml.index("<client>"):xml.index("</client>")]
    assert "<verificationMode>strict</verificationMode>" in client and "RejectCertificateHandler" in client


def _studio_hop_is_mutual_tls(s: dict) -> bool:
    """studio serves with a server folder and presents a client one for its probe; the assistant calls https and presents its own certificate."""
    st, a = s["studio"], s["studio-assistant"]
    mount = lambda c, role, d: any(str(v).endswith(f"/live/{c}-{role}:{d}:ro") for v in s[c].get("volumes", []))  # noqa: E731
    probe = st["healthcheck"]["test"]
    return (st["environment"].get("TLS_SERVER_DIR") == "/run/synapse/tls/server" and mount("studio", "server", "/run/synapse/tls/server")
            and st["environment"].get("TLS_CLIENT_DIR") == "/run/synapse/tls/client" and mount("studio", "client", "/run/synapse/tls/client")
            and "synapse.tls.probe" in probe and probe[probe.index("synapse.tls.probe") + 1].startswith("https://127.0.0.1:8804")
            and a["environment"].get("STUDIO_URL") == "https://studio:8804"
            and a["environment"].get("TLS_CLIENT_DIR") == "/run/synapse/tls/client" and mount("studio-assistant", "client", "/run/synapse/tls/client"))


def test_studio_hop_is_mutual_tls_with_no_allow_list_entry():
    assert _studio_hop_is_mutual_tls(merged())
    assert not [e for e in ALLOWED if "studio" in e[0] or "studio" in e[2]]


def _drop(s, svc, section, key):
    s[svc][section] = {k: v for k, v in s[svc][section].items() if k != key}
    return s


def test_mutant_certless_studio_assistant_client_fails():
    assert not _studio_hop_is_mutual_tls(_drop(merged(), "studio-assistant", "environment", "TLS_CLIENT_DIR"))
    s = merged()
    s["studio-assistant"]["volumes"] = [v for v in s["studio-assistant"]["volumes"] if "studio-assistant-client" not in str(v)]
    assert not _studio_hop_is_mutual_tls(s)


def test_mutant_studio_server_folder_dropped_fails():
    assert not _studio_hop_is_mutual_tls(_drop(merged(), "studio", "environment", "TLS_SERVER_DIR"))


def test_mutant_exception_re_added_is_flagged_by_the_scan_when_the_hop_is_plain():
    s = merged()
    s["studio-assistant"]["environment"]["STUDIO_URL"] = "http://studio:8804"
    assert violations(s)[0] == [("studio-assistant", "env STUDIO_URL", "http://studio:8804")]
    assert not _studio_hop_is_mutual_tls(s)


def test_agent_has_knowledge_url_https_and_a_client_cert_and_knowledge_allows_agent():
    """The agent reaches knowledge over https with its client cert mounted, and the policy lets identity agent search and record answers."""
    from synapse.tls.policies import KNOWLEDGE
    agent = merged()["agent"]
    assert agent["environment"]["KNOWLEDGE_URL"].startswith("https://knowledge:")
    assert agent["environment"]["TLS_CLIENT_DIR"] == "/run/synapse/tls/client"
    assert any("agent-client:/run/synapse/tls/client" in v for v in agent["volumes"])
    assert "agent" in KNOWLEDGE["POST /search"] and "agent" in KNOWLEDGE["POST /answers"]



def _livekit_hop_ok(s):
    c = s["callstate"]
    e = c["environment"]
    mounts = [v for v in c["volumes"] if v.endswith(":/run/synapse/tls/client:ro")]
    return (e["LIVEKIT_URL"] == "https://livekit:9980" and e.get("TLS_CLIENT_DIR") == "/run/synapse/tls/client" and len(mounts) == 1
            and "callstate-client" in mounts[0] and "livekit-tls" in c["depends_on"]
            and s["agent"]["environment"]["LIVEKIT_URL"] == "wss://livekit:9980"
            and s["agent"]["environment"].get("SSL_CERT_FILE", "").startswith("/run/synapse/tls/client/"))


def test_callstate_reaches_livekit_over_https_with_the_stack_ca():
    assert _livekit_hop_ok(merged())


@pytest.mark.parametrize("mutate", [
    lambda s: s["callstate"]["environment"].__setitem__("LIVEKIT_URL", "http://livekit:7880"),
    lambda s: s["callstate"]["environment"].pop("TLS_CLIENT_DIR"),
    lambda s: s["callstate"].__setitem__("volumes", [v for v in s["callstate"]["volumes"] if "client" not in v]),
    lambda s: s["agent"]["environment"].pop("SSL_CERT_FILE"),
])
def test_mutant_livekit_hop_without_the_ca_fails(mutate):
    s = merged()
    mutate(s)
    assert not _livekit_hop_ok(s)


# the local model profile under STACK_MTLS=1: stack.sh layers compose.local-models.yaml last, then its TLS restore

class _Local(yaml.SafeLoader):
    pass


_Local.add_constructor("!override", lambda ld, n: ld.construct_sequence(n))  # a list replaced, which merge() already does


def merged_local(restore: bool = True) -> dict:
    out = merged()
    for f in ["compose.local-models.yaml", *(["compose.local-models-mtls.yaml"] if restore else [])]:
        out = merge(out, yaml.load((DEPLOY / f).read_text(), Loader=_Local)["services"])
    return out


def test_local_profile_under_mtls_has_no_new_plain_hop():
    bad, _ = violations(merged_local())
    assert not bad, bad
    assert merged_local()["agent"]["environment"]["STT_SERVER_NAME"] == "egress"


def test_mutant_local_profile_without_its_tls_restore_sends_speech_in_plain():
    assert violations(merged_local(restore=False))[0] == [("agent", "env STT_URL", "http://model-relay:8711/v1")]


def test_the_one_plain_model_hop_of_the_local_profile_is_pinned():
    """Ollama has no TLS, so under mTLS the local profile keeps one plain hop: a model client to model-relay:11434, then the host.
    It sits in the providers file (swapped to the relay by SYNAPSE_MODEL_RELAY), where the env scan above cannot see it."""
    import tomllib
    s = merged_local()
    relay = s["model-relay"]["environment"]
    assert relay["EGRESS_HTTP_FORWARD"] == "11434=host.containers.internal:11434" and "EGRESS_ALLOW" not in relay
    for name in ("agent", "observer", "studio-assistant"):
        assert s[name]["environment"]["SYNAPSE_MODEL_RELAY"] == "model-relay", name
    providers = tomllib.loads((DEPLOY / "providers.local.toml").read_text())["providers"]
    assert {p["base_url"] for p in providers.values()} == {"http://127.0.0.1:11434/v1"}
