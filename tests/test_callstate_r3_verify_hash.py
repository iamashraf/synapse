"""callstate-1:M1 rest: the slow date hash of a chat verify start runs before the call's mutate, not under the app lock."""
from test_chat_verify import DOB, start  # noqa: F401  (the autouse sender fixture comes with the import below)
from test_chat_verify import demo_sender, env  # noqa: F401


def test_the_date_hash_runs_outside_the_app_lock(env, monkeypatch):
    from synapse.callstate import app as appmod
    real, owned = appmod._dob_hash, []

    def spy(*a, **kw):
        owned.append(env.app.state.store.lock._is_owned())
        return real(*a, **kw)
    monkeypatch.setattr(appmod, "_dob_hash", spy)
    assert start(env).json() == {"sent": True}
    assert owned and not any(owned)
