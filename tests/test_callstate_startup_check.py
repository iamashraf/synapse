"""call-state refuses to start when a route has no policy row."""
import pytest

from synapse.callstate.app import check_registered
from test_callstate_store import make_app


def test_unlisted_route_is_named_and_refused(tmp_path):
    app = make_app(tmp_path)
    app.add_api_route("/x", lambda: {}, methods=["GET"])
    with pytest.raises(ValueError, match="GET /x"):
        check_registered(app)


@pytest.mark.parametrize("sdk", [False, True])
@pytest.mark.parametrize("posture", ["", "1"])
def test_real_app_starts(tmp_path, monkeypatch, sdk, posture):
    d = tmp_path / "sdk"
    d.mkdir()
    monkeypatch.setenv("SDK_DIST", str(d)) if sdk else monkeypatch.delenv("SDK_DIST", raising=False)
    monkeypatch.setenv("TEST_RESET_TOKEN", "fake-reset-token-" + "x" * 20)
    monkeypatch.setenv("SYNAPSE_TEST_POSTURE", posture)
    make_app(tmp_path)


def test_create_app_refuses_a_route_with_no_route_entry(tmp_path, monkeypatch):
    from synapse.policy.routes import CALLSTATE_ROUTES
    monkeypatch.delitem(CALLSTATE_ROUTES, "GET /calls/{call_id}/state")
    with pytest.raises(ValueError, match="GET /calls/{call_id}/state"):
        make_app(tmp_path)


def test_create_app_refuses_a_route_missing_from_the_pinned_identity_table(tmp_path, monkeypatch):
    from synapse.tls import policies
    monkeypatch.delitem(policies.CALLSTATE, "GET /calls/{call_id}/state")
    with pytest.raises(ValueError, match="GET /calls/{call_id}/state: in one table only"):
        make_app(tmp_path)


def test_a_row_whose_route_is_absent_stops_startup(tmp_path, monkeypatch):
    from synapse.policy.routes import CALLSTATE_ROUTES, RouteSpec
    from synapse.tls import policies
    key = "POST /calls/{call_id}/later"
    monkeypatch.setitem(CALLSTATE_ROUTES, key, RouteSpec("call.chat_send", frozenset({"public"})))
    monkeypatch.setitem(policies.CALLSTATE, key, frozenset({"browser"}))
    with pytest.raises(ValueError, match=r"entries with no route: \['POST /calls/\{call_id\}/later'\]"):
        make_app(tmp_path)
