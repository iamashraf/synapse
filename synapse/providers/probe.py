"""The capability probe: asks an OpenAI-compatible server what its entry only declares, and writes a record that is
valid for that exact entry config. A check runs only for a capability the entry declares."""
import json
import os
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

from synapse.providers.adapters import OpenAICompatSDK
from synapse.providers.capabilities import ProbeRecord, config_hash, probe_path
from synapse.providers.errors import ModelRejected, ModelUnavailable
from synapse.providers.registry import Providers
from synapse.providers.secrets import read_secret_file

PROBE_TIMEOUT_S = 120.0  # a cold local model can take a while to load
FILLER = "word "  # about one token each; 3 characters per window token is about 0.75 of the declared window
ECHO = {"name": "probe_echo", "description": "Echo the text.",
        "input_schema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}
OTHER = {"name": "probe_other", "description": "Do nothing.", "input_schema": {"type": "object", "properties": {}}}
ASK = [{"role": "user", "content": "Call probe_echo with the text hi."}]
FAILURES = (ModelUnavailable, ModelRejected, ValueError)


def _tool_call(reply, name: str) -> bool:
    uses = [b for b in reply.content if b.type == "tool_use"]
    return len(uses) == 1 and uses[0].name == name and isinstance(uses[0].input, dict)


def run_probe(entry_name: str, providers: Providers, *, root: Path) -> ProbeRecord:
    entry = providers.cfg.providers[entry_name]
    if not entry.kind.startswith("openai"):
        raise ValueError(f"{entry_name}: only the openai kinds are probed")
    r = providers.resolve("voice", entry=entry_name)
    r = replace(r, retries=0, timeout_s=r.timeout_s or PROBE_TIMEOUT_S)
    key = read_secret_file(r.secret_file, entry=entry_name) if r.secret_file else None
    sdk, caps = OpenAICompatSDK(r, key), r.capabilities
    checks: dict[str, bool | None] = dict.fromkeys(
        ("streaming", "tools", "forced_tool", "usage", "context_window", "server_identity"))
    notes: list[str] = []
    timing: dict = {}

    def run(name: str, fn) -> None:
        try:
            checks[name] = bool(fn())
            if not checks[name] and not any(n.startswith(f"{name}:") for n in notes):
                notes.append(f"{name}: declared, but the server did not deliver it")
        except FAILURES as e:
            checks[name] = False
            notes.append(f"{name}: failed with {type(e).__name__}")

    def identity() -> bool:
        return entry.model in sdk.list_models()

    def streaming() -> bool:
        s = sdk.stream(max_tokens=32, messages=[{"role": "user", "content": "Say hello."}])
        timing.update(first_token_s=s["first_token_s"], tokens_per_s=s["tokens_per_s"], stream_usage=s["completion_tokens"])
        return s["chunks"] >= 1

    def usage() -> bool:
        reply = sdk.create(max_tokens=16, messages=[{"role": "user", "content": "Say hello."}])
        stream_ok = not caps.streaming or timing.get("stream_usage") is not None
        return not reply.usage.estimated and reply.usage.input_tokens > 0 and stream_ok

    def context() -> bool:
        prompt = FILLER * (caps.context_window * 3 // len(FILLER))
        counted = sdk.create(max_tokens=1, messages=[{"role": "user", "content": prompt}]).usage.input_tokens
        if counted > caps.context_window / 2:
            return True
        notes.append(f"context_window: context window smaller than declared: asked about {len(prompt) // 4} tokens, "
                     f"server counted {counted}")
        return False

    run("server_identity", identity)
    if caps.streaming:
        run("streaming", streaming)
    if caps.tools:
        run("tools", lambda: _tool_call(sdk.create(max_tokens=64, messages=ASK, tools=[ECHO]), "probe_echo"))
    if caps.forced_tool:
        run("forced_tool", lambda: _tool_call(sdk.create(
            max_tokens=64, messages=ASK, tools=[OTHER, ECHO], tool_choice={"type": "tool", "name": "probe_echo"}),
            "probe_echo"))
    if caps.usage != "none":
        run("usage", usage)
    if caps.context_window:
        run("context_window", context)
    sdk.close()
    rec = ProbeRecord(entry=entry_name, model=entry.model, config_hash=config_hash(entry),
                      probed_at=datetime.now(UTC).isoformat(timespec="seconds"), checks=checks,
                      first_token_s=timing.get("first_token_s"), tokens_per_s=timing.get("tokens_per_s"),
                      passed=all(v for v in checks.values() if v is not None), notes=notes)
    _write(probe_path(entry_name, root), rec)
    return rec


def _write(path: Path, rec: ProbeRecord) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(asdict(rec), f, indent=2)
    os.replace(tmp, path)
