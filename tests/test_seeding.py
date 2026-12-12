"""scripts/seed: the runner, its exit codes, and the console client against scripted answers."""
import subprocess

import httpx
import pytest

from seed_fixtures import ROOT, URL, seed  # noqa: F401  the fixture
from synapse.seeding.client import ConsoleClient
from synapse.seeding.core import StepFailed
from synapse.seeding.registry import ORDER


def test_list_shows_every_construct_in_order(seed):
    assert seed("list") == 0
    assert [line.split()[0] for line in seed.out] == list(ORDER)
    assert all(line.split()[1] in "SCKB" for line in seed.out)


@pytest.mark.parametrize("argv", [["nope"], []])
def test_a_usage_error_exits_2(seed, argv):
    with pytest.raises(SystemExit) as e:
        seed(*argv)
    assert e.value.code == 2


@pytest.mark.parametrize("argv", [["all", "--dry-run", "--check"], ["all", "--pack", "bogus"], ["all", "--pack", "slate:nope"]])
def test_a_wrong_flag_combination_is_exit_2(seed, argv, capsys):
    assert seed(*argv) == 2 and capsys.readouterr().err


def test_the_wrapper_script_runs_list():
    r = subprocess.run([str(ROOT / "scripts" / "seed"), "list"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and len(r.stdout.splitlines()) == len(ORDER)


def scripted(*answers):
    """A ConsoleClient over canned responses; `seen` records (method, path, step-up body)."""
    seen, queue, slept = [], list(answers), []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path, req.headers.get("x-csrf-token")))
        if req.url.path == "/api/login":
            return httpx.Response(204)
        if req.url.path == "/api/me":
            return httpx.Response(200, json={"csrf": "tok"})
        return queue.pop(0)
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url=URL)
    return ConsoleClient(http, URL, "op", "pw", slept.append), seen, slept


def test_a_rate_limit_waits_the_retry_after_then_retries():
    api, seen, slept = scripted(httpx.Response(429, headers={"Retry-After": "7"}, json={}), httpx.Response(200, json={"ok": 1}))
    assert api.call("GET", "/api/tools") == {"ok": 1} and slept == [7.0]


def test_a_rate_limit_that_never_clears_stops():
    api, _, slept = scripted(*[httpx.Response(429, json={"error": {"code": "rate_limited"}})] * 9)
    with pytest.raises(StepFailed, match="HTTP 429 rate_limited"):
        api.call("POST", "/api/tools", {})
    assert len(slept) == 5


def test_a_step_up_is_asked_once_with_the_challenge_then_the_request_repeats():
    refused = httpx.Response(403, json={"error": {"code": "step_up_required", "details": {"challenge": "c" * 64}}})
    api, seen, _ = scripted(refused, httpx.Response(200, json={}), httpx.Response(200, json={"done": 1}))
    assert api.call("POST", "/api/studio/blocks/tool/x/versions/v001/promote/live") == {"done": 1}
    assert [p for _, p, _ in seen if "stepup" in p] == ["/api/studio/stepup"]
    api2, seen2, _ = scripted(refused, httpx.Response(200, json={}), refused)
    with pytest.raises(StepFailed, match="403 step_up_required"):
        api2.call("POST", "/api/x")


def test_an_expired_session_signs_in_again_once_and_an_error_never_shows_the_body():
    api, seen, _ = scripted(httpx.Response(401, json={}), httpx.Response(200, json={"a": 1}))
    assert api.call("GET", "/api/tools") == {"a": 1} and sum(p == "/api/login" for _, p, _ in seen) == 2
    api, _, _ = scripted(httpx.Response(500, text="echoed secret hunter2"))
    with pytest.raises(StepFailed) as e:
        api.call("GET", "/api/tools")
    assert "hunter2" not in str(e.value) and "HTTP 500" in str(e.value)

