from synapse.studio import cosign

SHA = "d" * 64


class Fake:
    def __init__(self, reply=None):
        self.calls, self.reply = [], reply or {"ok": True}

    def __call__(self, identity, path, body):
        self.calls.append((identity, path, body))
        return self.reply


def test_cosign_posts_expected_body_with_owner_cli_identity(capsys):
    t = Fake()
    assert cosign.main(["agent", "card_help", "v002", SHA], transport=t) == 0
    assert t.calls == [("owner-cli", "/internal/studio/v1/cosign",
                        {"kind": "agent", "name": "card_help", "version": "v002", "sha": SHA})]
    assert capsys.readouterr().out.split() == ["v002", "d" * 12, "ok"]


def test_cosign_refuses_bad_sha_shape_before_sending(capsys):
    t = Fake()
    for argv in (["agent", "a", "v001", "abc"], ["agent", "a", "v001", "D" * 64], ["nope", "a", "v001", SHA],
                 ["agent", "A b", "v001", SHA], ["agent", "a", "1", SHA], ["agent", "a"]):
        assert cosign.main(argv, transport=t) == 2
    assert t.calls == []


def test_cosign_reports_a_refusal_without_dumping_the_reply(capsys):
    assert cosign.main(["agent", "a", "v001", SHA], transport=Fake({"ok": False, "code": "approval", "secret": "x"})) == 1
    out = capsys.readouterr()
    assert "approval" in out.err and "secret" not in out.out + out.err


def test_cosign_reads_the_studio_error_shape(capsys):
    reply = {"error": {"code": "stale_hash", "message": "version hash is stale", "issues": [], "request_id": "0" * 32}}
    assert cosign.main(["agent", "a", "v001", SHA], transport=Fake(reply)) == 1
    assert capsys.readouterr().err.strip() == "cosign refused: stale_hash"


def test_cosign_never_prints_key_material(capsys, tmp_path, monkeypatch):
    key = "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----"

    def boom(identity, path, body):
        raise OSError(f"cannot read {key}")

    cosign.main(["agent", "a", "v001", SHA], transport=boom)
    out = capsys.readouterr()
    assert "PRIVATE KEY" not in out.out + out.err and "AAAA" not in out.out + out.err
