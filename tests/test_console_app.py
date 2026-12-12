"""Console gateway shell: security headers, error shape, static app, body cap."""
import json
import re
from pathlib import Path
import logging

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from pydantic import BaseModel

from synapse.console.app import CSP, create_app
from synapse.console.errors import ApiError

HEADERS = {
    "content-security-policy": CSP,
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
    "permissions-policy": "microphone=(self), camera=(), geolocation=()",
}


class Body(BaseModel):
    n: int


def _router():
    r = APIRouter()

    @r.post("/api/t/body")
    def body(b: Body):
        return {"n": b.n}

    @r.get("/api/t/conflict")
    def conflict():
        raise ApiError(409, "publish_refused", "Cannot publish.", {"reasons": ["x"]})

    @r.get("/api/t/boom")
    def boom():
        raise RuntimeError("secret-text-from-exception")

    @r.get("/api/t/status/{code}")
    def status(code: int):
        raise ApiError(code, "thing", "A thing.")

    return r


@pytest.fixture
def web(tmp_path):
    d = tmp_path / "dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text("<html>app</html>")
    (d / "assets" / "app-abc123.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("TOP-SECRET")
    return d


BASE = "https://console.localhost:8900"


def client(web_dir=None, **kw):
    return TestClient(create_app(web_dir=web_dir, routers=[_router()], **kw), base_url=BASE, raise_server_exceptions=False)


def error(r, status, code):
    assert r.status_code == status
    body = r.json()
    assert set(body) == {"error"} and body["error"]["code"] == code and body["error"]["message"]
    assert re.fullmatch(r"[A-Z2-7]{10}", body["error"]["ref"])
    return body["error"]


def check_headers(r, api):
    for k, v in HEADERS.items():
        assert r.headers[k] == v, k
    assert ("no-store" in r.headers.get("cache-control", "")) == api


def test_csp_is_the_spec_policy():
    assert CSP.startswith("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self';")
    for d in ("frame-ancestors 'none'", "base-uri 'none'", "form-action 'self'", "object-src 'none'",
              "require-trusted-types-for 'script'", "trusted-types 'none'"):
        assert d in CSP


def test_health_open_and_headers(web):
    r = client(web).get("/api/health")
    assert r.status_code == 200 and r.json() == {"ok": True, "dev_banner": False}
    check_headers(r, api=True)


def test_headers_on_every_status(web, tmp_path):
    c = client(web)
    cases = [
        (c.get("/api/health"), 200, True),
        (c.get("/api/nope"), 404, True),
        (c.post("/api/t/body", json={"n": "x"}), 422, True),
        (c.post("/api/t/body", content=b"x" * (1024 * 1024 + 1), headers={"content-type": "application/json"}), 413, True),
        (c.get("/api/t/conflict"), 409, True),
        (c.get("/api/t/boom"), 500, True),
        (client(tmp_path / "missing").get("/"), 503, False),
        (c.get("/"), 200, False),
        (c.get("/assets/app-abc123.js"), 200, False),
    ]
    for r, status, api in cases:
        assert r.status_code == status
        check_headers(r, api)


def test_error_shapes(web):
    c = client(web)
    error(c.get("/api/nope"), 404, "not_found")
    e = error(c.post("/api/t/body", json={"n": "x"}), 422, "invalid_request")
    assert e["details"]["fields"][0]["loc"] == ["body", "n"]
    assert "x" not in json.dumps(e["details"]).replace("body", "")
    e = error(c.get("/api/t/conflict"), 409, "publish_refused")
    assert e["details"] == {"reasons": ["x"]}
    for status, code in [(400, "bad_request"), (401, "unauthorized"), (403, "forbidden"), (429, "rate_limited"), (503, "unavailable")]:
        r = c.get(f"/api/t/status/{status}")
        assert r.status_code == status and r.json()["error"]["code"] == "thing"
    error(c.post("/api/health"), 404, "not_found")
    error(c.post("/api/t/body", content=b"x" * (1024 * 1024 + 1), headers={"content-type": "application/json"}), 413, "body_too_large")
    error(c.post("/api/t/body", content=b"{}", headers={"content-length": "9999999"}), 413, "body_too_large")


def test_ref_is_fresh_per_response_and_is_in_its_log_line(web, caplog):
    caplog.set_level(logging.INFO)
    c = client(web)
    a, b = c.get("/api/nope").json()["error"], c.get("/api/nope").json()["error"]
    assert a["ref"] != b["ref"]
    logged = [json.loads(m) for m in caplog.messages if m.startswith("{")]
    assert {r["ref"] for r in logged} >= {a["ref"], b["ref"]}
    assert c.get("/api/nope?x=" + a["ref"]).json()["error"]["ref"] != a["ref"]


def test_unhandled_is_500_without_detail_and_one_log_line(web, caplog):
    caplog.set_level(logging.INFO)
    r = client(web).get("/api/t/boom?q=caller-speech", headers={"cookie": "syn_staff=abc"})
    e = error(r, 500, "internal_error")
    assert "details" not in e and "secret-text" not in r.text
    lines = [m for m in caplog.messages if "unhandled_error" in m]
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["event"] == "unhandled_error" and rec["error_type"] == "RuntimeError" and rec["path"] == "/api/t/boom"
    assert rec["ref"] == e["ref"]
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name == "synapse.console")
    assert not any(s in ours for s in ("secret-text", "caller-speech", "syn_staff"))


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/api/docs", "/api/openapi.json"])
def test_docs_routes_are_absent(web, path):
    r = client(web).get(path)
    if path.startswith("/api"):
        error(r, 404, "not_found")
    else:
        assert "swagger" not in r.text.lower() and "openapi" not in r.text.lower()


def test_spa_fallback_and_cache(web):
    c = client(web)
    r = c.get("/")
    assert r.text == "<html>app</html>" and r.headers["cache-control"] == "no-cache"
    r = c.get("/flows/some/client/route")
    assert r.text == "<html>app</html>"
    r = c.get("/assets/app-abc123.js")
    assert r.text == "console.log(1)" and "immutable" in r.headers["cache-control"] and "max-age=31536000" in r.headers["cache-control"]
    assert c.post("/flows").status_code == 405


@pytest.mark.parametrize("path", [
    "/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt", "/assets/..%2f..%2fsecret.txt",
    "/assets/%2e%2e/%2e%2e/secret.txt", "/%2fetc/passwd", "//etc/passwd", "/..\\secret.txt", "/link.txt", "/linkdir/secret.txt",
])
def test_no_traversal(web, tmp_path, path):
    (web / "link.txt").symlink_to(tmp_path / "secret.txt")
    (web / "linkdir").symlink_to(tmp_path, target_is_directory=True)
    r = client(web).get(path)
    assert "TOP-SECRET" not in r.text and "root:" not in r.text
    assert r.text == "<html>app</html>" or r.status_code in (400, 404)


def test_503_page_when_dir_absent_or_empty(tmp_path):
    (tmp_path / "empty").mkdir()
    for d in (None, tmp_path / "missing", tmp_path / "empty"):
        c = client(d)
        r = c.get("/flows")
        assert r.status_code == 503 and r.headers["content-type"].startswith("text/html")
        assert "not built" in r.text.lower()
        check_headers(r, api=False)
        assert c.get("/api/health").json() == {"ok": True, "dev_banner": False}
        error(c.get("/api/nope"), 404, "not_found")


def test_body_cap_is_configurable_and_small_bodies_pass(web):
    c = TestClient(create_app(web_dir=web, routers=[_router()], max_body=100), base_url=BASE, raise_server_exceptions=False)
    assert c.post("/api/t/body", json={"n": 1}).json() == {"n": 1}
    error(c.post("/api/t/body", json={"n": 1, "pad": "x" * 200}), 413, "body_too_large")


def test_host_must_match_exactly(web):
    c = client(web)
    for host in ("evil.example", "console.localhost", "console.localhost:8901", "127.0.0.1:8900", "localhost:8900",
                 "console.localhost:8900.evil.example"):
        r = c.get("/api/health", headers={"Host": host})
        assert r.status_code == 403 and r.json()["error"]["code"] == "host_not_allowed", host
        check_headers(r, True)
    assert c.get("/api/health").status_code == 200
    assert c.get("/", headers={"Host": "evil.example"}).status_code == 403


def test_dev_posture_also_allows_the_loopback_hosts(web):
    c = client(web, insecure_loopback_cookies=True)
    for host in ("console.localhost:8900", "127.0.0.1:8900", "localhost:8900"):
        assert c.get("/api/health", headers={"Host": host}).status_code == 200
    assert c.get("/api/health", headers={"Host": "127.0.0.1:9"}).status_code == 403


def test_public_origins_add_exactly_those_hosts(web):
    for dev in (False, True):
        c = client(web, insecure_loopback_cookies=dev, public_origins="https://console.localhost:8943")
        assert c.get("/api/health", headers={"Host": "console.localhost:8943"}).status_code == 200
        for host in ("console.localhost", "console.localhost:8944", "127.0.0.1:8943", "localhost:8943", "console.localhost:8943.evil.example"):
            assert c.get("/api/health", headers={"Host": host}).status_code == 403, host
    assert client(web).get("/api/health", headers={"Host": "console.localhost:8943"}).status_code == 403
    c = client(web, public_origins="https://console.localhost:443")
    assert c.get("/api/health", headers={"Host": "console.localhost"}).status_code == 200


@pytest.mark.parametrize("bad", [
    "http://console.localhost:8943", "https://console.localhost", "https://*:8943", "https://*.localhost:8943",
    "https://evil.example:8943", "https://console.localhost.evil.example:8943", "https://127.0.0.1:8943",
    "https://console.localhost:0", "https://console.localhost:70000", "https://console.localhost:8943/", " https://console.localhost:8943",
    "https://console.localhost:8943,", "https://user@console.localhost:8943"])
def test_a_bad_public_origin_stops_the_app(bad):
    with pytest.raises(ValueError, match="CONSOLE_PUBLIC_ORIGINS"):
        create_app(public_origins=bad)


def test_permissions_policy_on_every_response(web):
    r = client(web).get("/api/health")
    assert r.headers["permissions-policy"] == "microphone=(self), camera=(), geolocation=()"


def test_access_control_headers_are_stripped_everywhere(web):
    from fastapi import APIRouter
    from fastapi.responses import JSONResponse
    rt = APIRouter()

    @rt.get("/api/cors")
    def cors():
        return JSONResponse({"ok": 1}, headers={"Access-Control-Allow-Origin": "*", "access-control-allow-credentials": "true"})

    @rt.get("/api/cors-error")
    def cors_error():
        return JSONResponse({"x": 1}, status_code=500, headers={"Access-Control-Allow-Origin": "*"})

    c = TestClient(create_app(web_dir=web, routers=[rt]), base_url=BASE, raise_server_exceptions=False)
    for r in (c.get("/api/cors"), c.get("/api/cors-error"), c.options("/api/cors", headers={"Origin": "https://x", "Access-Control-Request-Method": "GET"}),
              c.get("/api/nothing"), c.post("/api/health")):
        assert not [h for h in r.headers if h.lower().startswith("access-control-")], r.request.url


def test_dev_banner_is_true_only_in_the_plain_http_posture(web):
    dev = TestClient(create_app(web_dir=web, insecure_loopback_cookies=True), base_url="http://localhost:8900")
    assert dev.get("/api/health").json() == {"ok": True, "dev_banner": True}
    assert client(web).get("/api/health").json() == {"ok": True, "dev_banner": False}


def test_an_http_exception_keeps_its_headers():
    from starlette.exceptions import HTTPException
    r = APIRouter()

    @r.get("/api/t/auth")
    def auth():
        raise HTTPException(401, headers={"WWW-Authenticate": "Bearer"})
    c = TestClient(create_app(routers=[r]), base_url=BASE, raise_server_exceptions=False)
    got = c.get("/api/t/auth")
    assert got.status_code == 401 and got.headers["www-authenticate"] == "Bearer"


def test_hsts_only_when_the_cookie_is_secure(web):
    dev = TestClient(create_app(web_dir=web, insecure_loopback_cookies=True), base_url="http://localhost:8900")
    assert "strict-transport-security" not in dev.get("/api/health").headers
    assert client(web).get("/api/nope").headers["strict-transport-security"].startswith("max-age=")


def test_hosts_follow_the_listen_port(web):
    for port, other in ((8900, 8912), (8912, 8900)):
        for dev, names in ((False, ("console.localhost",)), (True, ("console.localhost", "127.0.0.1", "localhost"))):
            c = TestClient(create_app(web_dir=web, port=port, insecure_loopback_cookies=dev), base_url=f"http://x:{port}")
            for n in names:
                assert c.get("/api/health", headers={"Host": f"{n}:{port}"}).status_code == 200, (port, dev, n)
                assert c.get("/api/health", headers={"Host": f"{n}:{other}"}).status_code == 403
        secure = TestClient(create_app(web_dir=web, port=port), base_url=f"http://x:{port}")
        assert secure.get("/api/health", headers={"Host": f"localhost:{port}"}).status_code == 403


def test_csp_connect_src_is_exactly_the_livekit_url_default_and_mtls():
    from synapse.console.app import DEFAULT_LIVEKIT_WS, csp_for, livekit_ws
    assert livekit_ws({}) == DEFAULT_LIVEKIT_WS == "ws://call.localhost:9980"
    assert "connect-src 'self' ws://call.localhost:9980; media-src" in csp_for(livekit_ws({}))
    wss = livekit_ws({"LIVEKIT_WS_URL": "wss://call.localhost:9980"})
    assert wss == "wss://call.localhost:9980"
    assert csp_for(wss) == csp_for(DEFAULT_LIVEKIT_WS).replace("ws://call.localhost:9980", wss)
    assert "connect-src 'self' wss://call.localhost:9980; media-src" in csp_for(wss)


def test_a_bad_livekit_url_falls_back_to_the_default_and_never_widens_the_policy():
    from synapse.console.app import livekit_ws
    for bad in ("*", "wss://*.example.com", "https://x:9980", "wss://a.b:9980; script-src *", "wss://a b", "wss://a.b/path", "ws://", "", "wss://-.", "wss://a..b", "wss://a.b:0", "wss://a.b:99999", "wss://a.b:65536", "wss://.a"):
        assert livekit_ws({"LIVEKIT_WS_URL": bad}) == "ws://call.localhost:9980", bad


def test_the_web_csp_literal_matches_the_gateway_default():
    ts = (Path(__file__).resolve().parents[1] / "synapse/console/web/csp.ts").read_text()
    assert "DEFAULT_LIVEKIT_WS = 'ws://call.localhost:9980'" in ts


def test_mtls_page_meta_policy_follows_the_header(web, monkeypatch):
    import synapse.console.app as app_mod
    real = (Path(__file__).parent / "fixtures" / "console_index_built.html").read_text()
    assert "connect-src &#39;self&#39; ws://call.localhost:9980;" in real
    (web / "index.html").write_text(real)
    assert "ws://call.localhost:9980" in client(web).get("/desk").text
    monkeypatch.setattr(app_mod, "LIVEKIT_WS", "wss://call.localhost:9980")
    body = client(web).get("/desk").text
    assert "connect-src &#39;self&#39; wss://call.localhost:9980;" in body and "ws://call" not in body
    (web / "index.html").write_text("<meta content=\"x; connect-src 'self' ws://call.localhost:9980; y\">")
    assert "connect-src 'self' wss://call.localhost:9980;" in client(web).get("/desk").text


def test_built_index_meta_still_has_the_shape_the_rewrite_matches():
    """Drift guard: if a fresh `npm run build` changes how the meta is written, the fixture must be refreshed on purpose."""
    built = Path(__file__).resolve().parents[1] / "synapse/console/web/dist/index.html"
    if not built.exists():
        pytest.skip("console not built")
    fixture = (Path(__file__).parent / "fixtures" / "console_index_built.html").read_text()
    seg = lambda t: re.search(r"connect-src[^;]*;", t).group(0)  # noqa: E731
    assert seg(built.read_text()) == seg(fixture)
