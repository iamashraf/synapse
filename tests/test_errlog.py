import logging

from synapse import errlog


def test_one_line_per_site_and_class_per_window(caplog, monkeypatch):
    monkeypatch.setattr(errlog, "_last", {})
    now = [100.0]
    clock = lambda: now[0]  # noqa: E731
    with caplog.at_level(logging.WARNING, logger="synapse.errlog"):
        errlog.warn_limited("export", ValueError("card 4111111111111111"), clock=clock)
        errlog.warn_limited("export", ValueError("again"), clock=clock)  # same site and class: held back
        errlog.warn_limited("export", KeyError("x"), clock=clock)  # another class: its own line
        now[0] += errlog.WINDOW
        errlog.warn_limited("export", ValueError("later"), clock=clock)
    assert [r.getMessage() for r in caplog.records] == ["export failed: ValueError", "export failed: KeyError",
                                                        "export failed: ValueError"]
    assert "4111" not in caplog.text  # the class only, never the message
