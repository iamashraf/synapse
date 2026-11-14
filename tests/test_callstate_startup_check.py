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
