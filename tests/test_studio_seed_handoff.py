"""With the studio service running, the seed hands itself over: the service releases it on its own audit chain, and
studio-assistant (never the seed) runs the model eval."""
import threading
import time

import pytest

from synapse.audit.chain import Chain as FileChain
from synapse.audit.keys import KeyRing, keygen
from synapse.studio import seed
from test_studio_seed import NAMES, studio  # noqa: F401

WORKER = seed.Actor("studio-assistant", "worker", "assistant", None)


def assistant(studio):
    """One claim and report, as studio-assistant does: every scenario passes."""
    if job := studio.claim_eval(subject=WORKER):
        ids = [s["id"] for s in job["record"]["definition"]["scenarios"]]
        studio.finish_eval(job["name"], job["version"], {i: [True] * 3 for i in ids}, subject=WORKER)


def test_the_seed_waits_for_the_assistant(studio):
    studio.agent_eval = True
    out = seed.seed(studio, wait=lambda s, n, v: seed.wait_gate(s, n, v, sleep=lambda _: assistant(s)))
    assert set(out) == NAMES and all(out.values())


def test_the_wait_is_bounded_and_names_the_assistant(studio):
    studio.agent_eval = True
    now = iter(range(0, 10**6, 600))
    with pytest.raises(RuntimeError, match="studio-assistant"):
        seed.seed(studio, wait=lambda s, n, v: seed.wait_gate(s, n, v, sleep=lambda _: None, clock=lambda: next(now)))


def env_for(tmp_path):
    keygen(tmp_path / "keys")
    return {"STUDIO_DB": str(tmp_path / "studio.db"), "AUDIT_DIR": str(tmp_path / "audit"),
            "AUDIT_KEY_DIR": str(tmp_path / "keys"), "STUDIO_AGENT_EVAL": "1"}


def test_with_the_chain_held_the_running_service_does_the_seed(tmp_path, studio, capsys):
    env = env_for(tmp_path)
    held = FileChain("studio", tmp_path / "audit", KeyRing(tmp_path / "keys"))
    held.open()
    studio.agent_eval = True
    stop = threading.Event()

    def worker():
        while not stop.is_set():
            assistant(studio)
            time.sleep(0.05)

    for target, args in ((seed.serve, (studio, tmp_path, stop, 0.05)), (worker, ())):
        threading.Thread(target=target, args=args, daemon=True).start()
    try:
        assert seed.main(env) == 0
    finally:
        stop.set()
        held.close()
    assert "lost_card: v001" in capsys.readouterr().out and not (tmp_path / "seed.request").exists()


def test_no_service_to_take_the_request_is_an_error(tmp_path, capsys):
    env = env_for(tmp_path)
    held = FileChain("studio", tmp_path / "audit", KeyRing(tmp_path / "keys"))
    held.open()
    assert seed.request(tmp_path, pickup_s=0.1) == 1
    held.close()
    assert "no running studio" in capsys.readouterr().err and not (tmp_path / "seed.request").exists()
