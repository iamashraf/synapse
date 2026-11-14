"""The PII log filter in a real child process: stdout JSON of livekit's setup_logging, and the job-process LogQueue path."""
import ast
import json
import logging
import os
import socket
import subprocess
import sys
from pathlib import Path

from livekit.agents.cli.log import JsonFormatter
from livekit.agents.ipc.log_queue import LogQueueListener
from livekit.agents.utils.aio import duplex_unix

ROOT = Path(__file__).resolve().parents[1]
RAW = "my pin is 4821 and card 4111 1111 1111 1111"
LOG = ('lg = logging.getLogger("livekit.agents")\n'
       f'lg.warning("skipping user input", extra={{"lk.pii.user_input": {RAW!r}, "speech_id": "sp_9 ordinary sentence"}})\n')
IMPORT = "import synapse.workers.common\n"
STDOUT_CHILD = ("import logging, sys\n{imp}from livekit.agents.cli.log import setup_logging\n"
                "setup_logging('INFO', False, False)\n" + LOG)
QUEUE_CHILD = ("import logging, sys\n{imp}from livekit.agents.ipc.log_queue import LogQueueHandler\n"
               "from livekit.agents.utils.aio import duplex_unix\nimport socket\n"
               "h = LogQueueHandler(duplex_unix._Duplex.open(socket.socket(fileno=int(sys.argv[1]))))\n"
               "logging.getLogger().addHandler(h); logging.getLogger().setLevel('INFO')\n" + LOG +
               "h.close(); h.thread.join()\n")


def _run(code, *args, pass_fds=()):
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    return subprocess.run([sys.executable, "-c", code, *args], cwd=ROOT, env=env, capture_output=True, text=True,
                          timeout=60, pass_fds=pass_fds)


def _stdout(imp):
    p = _run(STDOUT_CHILD.replace("{imp}", imp))
    assert p.returncode == 0, p.stderr
    return p.stdout


def _queue(imp):
    """Parent side: the real LogQueueListener replays the child's pickled records onto the parent's handler, as supervised_proc does."""
    a, b = socket.socketpair()
    lines, h = [], logging.Handler()
    fmt = JsonFormatter()
    h.emit = lambda r: lines.append(fmt.format(r))
    root = logging.getLogger()
    root.handlers.insert(0, h)  # first: a filtered handler ahead of us would mutate the shared record
    old = root.level
    root.setLevel(logging.INFO)
    lis = LogQueueListener(duplex_unix._Duplex.open(a), lambda r: None)
    lis.start()
    try:
        p = _run(QUEUE_CHILD.replace("{imp}", imp), str(b.fileno()), pass_fds=(b.fileno(),))
        b.close()
        assert p.returncode == 0, p.stderr
        lis.stop()
    finally:
        root.removeHandler(h)
        root.setLevel(old)
    return "\n".join(lines)


def _check_masked(out):
    assert "skipping user input" in out and "sp_9 ordinary sentence" in out
    assert "4821" not in out and "4111" not in out


def test_stdout_json_masked():
    out = _stdout(IMPORT)
    json.loads(out.strip().splitlines()[-1])
    _check_masked(out)


def test_logqueue_path_masked():
    _check_masked(_queue(IMPORT))


def test_control_without_common_leaks_stdout():
    assert "4821" in _stdout("")


def test_control_without_common_leaks_logqueue():
    assert "4821" in _queue("")


def test_worker_entrypoint_imports_common():
    tree = ast.parse((ROOT / "synapse/workers/agent.py").read_text())
    assert any(isinstance(n, ast.ImportFrom) and n.module == "synapse.workers.common" for n in tree.body)
