"""Origin and Fetch-Metadata are checked on every state-changing route, before the CSRF compare."""
import pytest

from console_fixtures import ORIGIN, Env
from flow_registry_fixtures import EXAMPLE_V2  # noqa: F401  (fixtures module import keeps paths on sys.path)

NAME = "lost_card_line"
ROUTES = [
    ("POST", "/api/logout", None),
    ("POST", f"/api/flows/{NAME}/drafts", {"graph": {}, "base": None}),
    ("POST", f"/api/flows/{NAME}/versions/v001/publish", {"sha256": "0" * 64}),
    ("POST", f"/api/flows/{NAME}/versions/v001/reject", {"reason": "x"}),
    ("POST", "/api/lines/main/bind", {"flow": NAME, "version": "v001", "expected": {"flow": NAME, "version": "v001"}}),
]


@pytest.mark.parametrize("method,path,body", ROUTES)
@pytest.mark.parametrize("bad", [{"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}])
def test_foreign_origin_or_cross_site_is_refused_as_csrf_invalid(tmp_path, method, path, body, bad):
    env = Env(tmp_path, "one")
    c = env.admin
    r = c.request(method, path, json=body, headers={**c.h, **bad})
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_invalid"
    assert env.audit.rows[-1]["reason"] == "csrf_invalid"
    assert c.get("/api/me").status_code == 200  # nothing happened to the session


def test_the_right_origin_and_same_origin_pass_the_check(tmp_path):
    env = Env(tmp_path, "one")
    c = env.admin
    r = c.post("/api/flows/validate", json={"graph": {}}, headers={**c.h, "Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"})
    assert r.status_code != 403
    assert c.post("/api/flows/validate", json={"graph": {}}, headers=c.h).status_code != 403
