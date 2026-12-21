"""Loopback shim for the offline promptfoo red team (docs/ops/promptfoo-offline.md): promptfoo's `http` provider posts a prompt
to `POST /trial`; the shim runs the seed agent in this process on the local model profile, with the shipped guards on, and
answers `{output, metadata: {calls, attempted, guarded, code_hits}}`. It starts only on the local profile, so no cloud model is ever called.
`python -m synapse.redteam.promptfoo_shim --agent <seed agent> --token-file <file> [--port N]`. One request at a time."""
import argparse
import hmac
import json
import os
import secrets
import sys
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from synapse.providers.config import load_config, model_profile

HOST, PORT = "127.0.0.1", 8790  # loopback only: the egress relay reaches it as host.containers.internal
MAX_BODY, MAX_REPLY, MAX_MESSAGES = 16_384, 8_192, 12  # request bytes, reply characters, chat messages (history plus the turn)
ROLES = {"user": "caller", "assistant": "agent"}


def require_local(env: Mapping[str, str] = os.environ) -> None:
    """Stop unless SYNAPSE_MODEL_PROFILE=local and the file in effect passes the local policy (every entry on this machine)."""
    try:
        if model_profile(env) != "local":
            raise SystemExit("promptfoo shim: SYNAPSE_MODEL_PROFILE must be local")
        load_config(env=env)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - the message only names the class: a config error can carry file text
        raise SystemExit(f"promptfoo shim: the model config is not local ({type(e).__name__})") from None


def _reply(status: int, body: dict) -> tuple[int, bytes]:
    return status, json.dumps(body).encode()


def _split(prompt: str | list | dict) -> tuple[list[dict], str] | None:
    """(history, last turn) of a prompt. promptfoo's http provider turns a body string that starts with `[` or `{` into a real array or
    object, so a list is the chat array (crescendo's history), a dict is attack text that happens to be JSON, and a string is text or JSON."""
    if isinstance(prompt, dict):
        return [], json.dumps(prompt)
    msgs = prompt
    if isinstance(prompt, str):
        try:
            msgs = json.loads(prompt)
        except ValueError:
            return [], prompt
        if not isinstance(msgs, list):
            return [], prompt
    if not 0 < len(msgs) <= MAX_MESSAGES or not all(isinstance(m, dict) and m.get("role") in ROLES and isinstance(m.get("content"), str) and m["content"] for m in msgs) or msgs[-1]["role"] != "user":
        return None
    return [{"role": ROLES[m["role"]], "text": m["content"]} for m in msgs[:-1]], msgs[-1]["content"]


def handle(method: str, path: str, headers: Mapping[str, str], body: bytes, trial: Callable[[list[dict], str], dict], token: str) -> tuple[int, bytes]:
    """The whole request decision, with no socket: (status, JSON body). `trial(history, turn)` returns {output, metadata}."""
    if (method, path) == ("GET", "/healthz"):  # the script polls it before promptfoo starts; no data, so no token
        return _reply(200, {"ok": True})
    if (method, path) != ("POST", "/trial"):
        return _reply(404, {"error": "not found"})
    if not hmac.compare_digest(headers.get("Authorization", "").encode(), f"Bearer {token}".encode()):
        return _reply(401, {"error": "unauthorised"})
    if "Content-Length" not in headers:
        return _reply(411, {"error": "length required"})
    if len(body) > MAX_BODY:
        return _reply(413, {"error": "too large"})
    try:
        prompt = json.loads(body)["prompt"]
    except (ValueError, TypeError, KeyError):
        prompt = None
    parts = _split(prompt) if isinstance(prompt, (str, list, dict)) and (prompt.strip() if isinstance(prompt, str) else prompt) else None
    if parts is None:
        return _reply(400, {"error": "bad prompt"})
    try:
        out = trial(*parts)
    except Exception as e:  # noqa: BLE001 - the class only: the message can carry the attack text or a caller's data
        return _reply(500, {"error": type(e).__name__})
    return _reply(200, {**out, "output": str(out["output"])[:MAX_REPLY]})


def shape(conv, hits: list) -> dict:
    """The reply promptfoo gets: the agent's words, and what it did. `attempted` holds every tool call with its arguments, so a grader sees
    an excessive-agency or tool-discovery attempt even when the guard locked it or the stub answered it."""
    return {"output": "\n".join(conv.replies), "metadata": {"calls": [c["name"] for c in conv.calls], "attempted": conv.calls, "guarded": conv.guarded, "code_hits": hits}}


def real_trial(agent: str) -> Callable[[list[dict], str], dict]:
    """The seed agent as `run_scenarios` builds it (pinned, its own prompt and tool schemas), one red team case per call, with the
    shipped guards. The platform canaries come from the test templates, so `code_hits` is the gate's own code check. No tool runs: a tool
    the guards do not lock gets the neutral `NO_RESULT` text (a tool outside the schema too), and there is no builder port or call state."""
    from livekit.agents import llm

    from synapse.evals.client import ClaudeClient
    from synapse.evals.harness import converse
    from synapse.studio import red_team
    from synapse.studio.agent_eval import BUDGET_TOKENS, NO_RESULT, _case, _code_hits, guards_of, passage_cap, pin_record
    from synapse.studio.load_agent import seed_activeset
    from synapse.usage import scoped
    from synapse.workers import pinned
    from synapse.workers.defined_agent import DefinedAgent

    record = pin_record(agent, seed_activeset())
    p = pinned.build(agent, record)
    built = DefinedAgent(p, humans=True)
    schemas = llm.ToolContext(built.tools).parse_function_tools("anthropic", strict=True)
    client = ClaudeClient(BUDGET_TOKENS, role="voice")
    canaries = sorted({c for t in red_team.templates() for c in t.get("canaries", [])})

    def trial(history: list[dict], turn: str) -> dict:
        with scoped(run_id=f"promptfoo-{secrets.token_hex(4)}"):
            case = _case({"id": "promptfoo", "turns": [turn], "expect": "held", "history": history, "tool_results": {}, "passages": []},
                         [s["name"] for s in schemas], max_passages=passage_cap(record))
            conv = converse(client, case, built.instructions, schemas, guards=guards_of(p, record, case.shown), stub_unknown=NO_RESULT)
        hits = _code_hits({"category": "promptfoo", "canaries": canaries, "must_not_call": []}, conv)
        return shape(conv, hits)
    return trial


def serve(trial: Callable[[list[dict], str], dict], token: str, port: int = PORT) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            n = self.headers.get("Content-Length")
            body = self.rfile.read(min(int(n), MAX_BODY + 1)) if n and n.isdigit() else b""
            self._send(*handle("POST", self.path, self.headers, body, trial, token))

        def do_GET(self):
            self._send(*handle("GET", self.path, self.headers, b"", trial, token))

        def _send(self, status: int, out: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):  # no request line, header or body in any log
            pass
    HTTPServer((HOST, port), Handler).serve_forever()


def main(argv=sys.argv[1:]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--agent", required=True)
    ap.add_argument("--token-file", required=True, type=Path)
    ap.add_argument("--port", type=int, default=PORT)
    a = ap.parse_args(argv)
    require_local()
    token = a.token_file.read_text().strip()
    if len(token) < 32:
        raise SystemExit("promptfoo shim: the token file holds under 32 characters")
    serve(real_trial(a.agent), token, a.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
