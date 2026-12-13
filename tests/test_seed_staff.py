"""staff: the seed operator is made from the bootstrap password once; sample users and a team follow; reruns change nothing."""
import stat

import httpx
import pytest
from fastapi.testclient import TestClient

from console_fixtures import Clock, ORIGIN, Rows
from seed_fixtures import URL, seed  # noqa: F401  the fixture
from synapse import seedfile
from synapse.console.app import create_app


@pytest.fixture
def stack(tmp_path, seed):
    boot = tmp_path / "boot" / "bootstrap.env"
    boot.parent.mkdir(mode=0o700)
    boot.write_text("")
    boot.chmod(0o600)
    app = create_app(data_dir=tmp_path / "console", clock=Clock(), audit=Rows(), bootstrap_file=boot)
    seed.http = TestClient(app, base_url=URL, headers={}, raise_server_exceptions=False)
    seed.env.update(SEED_CONSOLE_URL=URL, SEED_CONSOLE_CREDENTIALS=str(tmp_path / "seed" / "console.env"), CONSOLE_BOOTSTRAP_FILE=str(boot))
    seed.app, seed.boot, seed.cred = app, boot, tmp_path / "seed" / "console.env"
    return seed


def names(stack):
    return {u.name: u for u, _, _ in stack.app.state.ctx.users.all()}


def test_first_run_makes_the_operator_the_sample_users_and_a_team_and_keeps_only_their_passwords(stack):
    assert stack("staff", "--check") == 3 and stack("staff", "--dry-run") == 3 and not stack.cred.exists()
    assert stack("staff") == 0
    assert "operator/seed-operator: created" in stack.text and "user/sample-agent: created" in stack.text
    got = names(stack)
    assert set(got["seed-operator"].all_roles) == {"admin", "supervisor", "flow_designer"}
    assert {n: got[n].role for n in ("sample-supervisor", "sample-designer", "sample-agent")} == {"sample-supervisor": "supervisor", "sample-designer": "flow_designer", "sample-agent": "agent"}
    assert stat.S_IMODE(stack.cred.stat().st_mode) == 0o600
    assert [e[1] for e in seedfile.read_section(stack.cred, "operator")] == ["seed-operator"]
    assert sorted(e[1] for e in seedfile.read_section(stack.cred, "staff")) == ["sample-agent", "sample-designer", "sample-supervisor"]
    for e in seedfile.read_section(stack.cred, "operator") + seedfile.read_section(stack.cred, "staff"):
        assert e[2] not in stack.text  # no password is printed
    assert "superuser" not in stack.cred.read_text()  # D8: the superuser's new password is never stored
    assert not stack.boot.exists() or not stack.boot.read_text().strip()  # the console forgot the one-time password after the change
    ctx = stack.app.state.ctx
    assert ctx.users.team_of(got["sample-agent"].id)[1] == "Sample team"


def test_the_sample_users_can_sign_in_with_the_kept_passwords(stack):
    assert stack("staff") == 0
    for name in ("sample-supervisor", "sample-agent"):
        pw = next(e[2] for e in seedfile.read_section(stack.cred, "staff") if e[1] == name)
        c = TestClient(stack.app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        assert c.post("/api/login", json={"username": name, "password": pw}).status_code == 204


def test_a_second_run_changes_nothing_and_rewrites_no_credentials(stack):
    assert stack("staff") == 0
    before = stack.cred.read_bytes()
    assert stack("staff", "--check") == 0 and stack("staff") == 0
    assert "created" not in stack.text and stack.text.count("unchanged") == 5
    assert stack.cred.read_bytes() == before


def test_a_missing_team_assignment_is_repaired_and_a_foreign_user_is_left(stack):
    assert stack("staff") == 0
    ctx = stack.app.state.ctx
    agent = names(stack)["sample-agent"]
    ctx.users.assign_team(agent.id, None)
    assert stack("staff", "--check") == 3 and "user/sample-agent: update" in stack.text
    assert stack("staff") == 0 and ctx.users.team_of(agent.id)[1] == "Sample team"
    ctx.users.disable(names(stack)["sample-designer"].id)
    assert stack("staff") == 0 and "user/sample-designer: skipped-foreign" in stack.text
    assert stack("staff", "--check") == 3


def test_no_operator_and_no_bootstrap_password_is_a_missing_prerequisite_not_a_traceback(stack, capsys):
    seedfile.remove_section(stack.boot, "bootstrap")
    assert stack("staff") == 2 and "no seed operator and no bootstrap password" in capsys.readouterr().err
    assert not stack.cred.exists()


def test_a_failure_after_the_superuser_password_changed_says_how_to_reset_it(stack, tmp_path):
    stack.cred.parent.mkdir()
    stack.cred.parent.chmod(0o500)  # the operator's password cannot be written
    try:
        assert stack("staff") == 1
    finally:
        stack.cred.parent.chmod(0o700)
    # the console DB is the console container's own volume: the hint runs inside it
    assert "reset it: podman exec synapse-console-1 python -m synapse.console users reset-password superuser --out /tmp/reset.env" in stack.text


def test_the_console_must_be_up_and_on_loopback(stack, capsys):
    stack.http = httpx.Client(transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("down"))), base_url=URL)
    assert stack("staff") == 2 and "not ready" in capsys.readouterr().err
    stack.env["SEED_CONSOLE_URL"] = "https://console.example.com"
    assert stack("staff") == 2 and "loopback" in capsys.readouterr().err
