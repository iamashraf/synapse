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


def _later_row(monkeypatch, key, pending=True):
    """A row in both tables for a route this app does not have, listed as pending or not."""
    from synapse.callstate import app as app_mod
    from synapse.policy.routes import CALLSTATE_ROUTES, RouteSpec
    from synapse.tls import policies
    monkeypatch.setitem(CALLSTATE_ROUTES, key, RouteSpec("call.chat_send", frozenset({"public"})))
    monkeypatch.setitem(policies.CALLSTATE, key, frozenset({"browser"}))
    if pending:
        monkeypatch.setattr(app_mod, "PENDING_ROWS", app_mod.PENDING_ROWS | {key})


def test_a_pending_row_whose_route_is_absent_does_not_stop_startup(tmp_path, monkeypatch):
    from synapse.callstate.app import policy_for
    from synapse.tls.asgi import check_policy
    _later_row(monkeypatch, "POST /calls/{call_id}/later")
    app = make_app(tmp_path)
    assert "POST /calls/{call_id}/later" not in app.state.routes and "POST /calls/{call_id}/later" not in policy_for(app)
    check_policy(app, policy_for(app))  # the TLS listener's own strict check passes too


def test_a_stale_row_not_listed_as_pending_still_stops_startup(tmp_path, monkeypatch):
    _later_row(monkeypatch, "POST /calls/{call_id}/later", pending=False)
    with pytest.raises(ValueError, match=r"entries with no route: \['POST /calls/\{call_id\}/later'\]"):
        make_app(tmp_path)


def test_a_registered_route_with_no_row_stops_startup_even_when_listed_as_pending(tmp_path, monkeypatch):
    from synapse.callstate import app as app_mod
    from synapse.policy.routes import CALLSTATE_ROUTES
    monkeypatch.setattr(app_mod, "PENDING_ROWS", app_mod.PENDING_ROWS | {"GET /calls/{call_id}/state"})
    monkeypatch.delitem(CALLSTATE_ROUTES, "GET /calls/{call_id}/state")
    with pytest.raises(ValueError, match=r"routes with no entry: \['GET /calls/\{call_id\}/state'\]"):
        make_app(tmp_path)
