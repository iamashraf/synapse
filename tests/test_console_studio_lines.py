"""GET /api/studio/lines: the studio lines the Caller simulator may offer (an active, enabled binding), read from the studio."""
import httpx

from test_console_studio_lifecycle import Env, err

BASE = "/internal/studio/v1"
LIVE = {"version": "v003", "sha256": "0" * 64, "disabled": False, "regate": False}


def binding(name, live, **body):
    return {"kind": "binding", "name": name, "live": live, "latest": None, "test": None}, \
        {"line": name, "label": name.title(), "number": None, "flow": "f_one", "version": "v002", "exposure": "public", **body}


def env_for(tmp_path, rows, bodies):
    def handler(request):
        path = request.url.path.removeprefix(BASE)
        if path == "/blocks":
            return httpx.Response(200, json={"items": rows, "next": None})
        name = path.split("/")[3]
        return httpx.Response(500, json={}) if name == "broken" else httpx.Response(200, json={"body": bodies[name]})
    return Env(tmp_path, httpx.AsyncClient(base_url="http://studio:8804", transport=httpx.MockTransport(handler)))


def test_active_bindings_are_listed_with_number_and_exposure(tmp_path):
    (r1, b1), (r2, b2) = binding("dispute_desk", LIVE, number="+1 555 0100"), binding("trial", LIVE, exposure="test_only")
    env = env_for(tmp_path, [r1, r2], {"dispute_desk": b1, "trial": b2})
    r = env.send(env.login("alice"), "GET", "/api/studio/lines")
    assert r.status_code == 200, r.text
    assert r.json()["items"] == [
        {"id": "dispute_desk", "label": "Dispute_Desk", "number": "+1 555 0100", "flow": "f_one", "version": "v002", "test_only": False},
        {"id": "trial", "label": "Trial", "number": None, "flow": "f_one", "version": "v002", "test_only": True}]


def test_not_live_disabled_other_kinds_and_unreadable_are_left_out(tmp_path):
    rows, bodies = [], {}
    for name, live in (("only_draft", None), ("switched_off", {**LIVE, "disabled": True}), ("good", LIVE), ("broken", LIVE)):
        row, body = binding(name, live)
        rows.append(row)
        bodies[name] = body
    rows.append({"kind": "flow", "name": "f_one", "live": LIVE})
    env = env_for(tmp_path, rows, bodies)
    r = env.send(env.login("sue"), "GET", "/api/studio/lines")  # superuser: sim.run and studio.read
    assert [i["id"] for i in r.json()["items"]] == ["good"]


def test_an_agent_cannot_read_it(tmp_path):
    env = env_for(tmp_path, [], {})
    err(env.send(env.login("ann"), "GET", "/api/studio/lines"), 403, "forbidden")
