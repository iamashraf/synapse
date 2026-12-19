"""The latency budget (synapse/workers/latency_budget.py) against the code, the compose file, the installed LiveKit
library and the table in docs/ops/latency-budget.md. A changed default fails here until its budget row, with the
reason beside it, and the doc row are changed too."""
import inspect
from pathlib import Path

import yaml

from synapse.workers import latency_budget as budget

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "ops" / "latency-budget.md"
TABLES = {"Worker code": budget.CODE, "Compose environment of the agent": budget.COMPOSE_ENV,
          "Compose CPU limits": budget.COMPOSE_CPUS, "LiveKit library defaults relied on": budget.LIBRARY}


def _services() -> dict:
    return yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["services"]


def shown(value) -> str:
    return "not set" if value is None else "empty" if value == "" else f"`{value}`"


def doc_rows(table: dict) -> list[str]:
    return [f"| `{name}` | {shown(value)} | {reason} |" for name, (value, reason) in table.items()]


def test_every_code_setting_has_its_budgeted_value():
    now, want = budget.current(), {name: value for name, (value, _) in budget.CODE.items()}
    assert now.keys() == want.keys()
    assert {k: v for k, v in now.items() if v != want[k]} == {}, "a latency default changed: update its row and reason in latency_budget.py"


def test_the_agent_environment_in_compose_has_its_budgeted_defaults():
    env = _services()["agent"]["environment"]
    for name, (default, _) in budget.COMPOSE_ENV.items():
        if default is None:
            assert name not in env, name
        else:
            assert env[name] == f"${{{name}:-{default}}}", name
    listed = {n for n in env if n.startswith(("SPEECH_", "VAD_"))} - {"SPEECH_VOICE", "SPEECH_FILLER_VARIANTS", "SPEECH_AWAY_TIMEOUT",
                                                                     "SPEECH_DIGIT_MIN", "SPEECH_DIGIT_MAX", "SPEECH_DIGIT_WINDOW"}
    assert listed <= budget.COMPOSE_ENV.keys(), "a new speech setting in compose has no budget row"


def test_the_cpu_limits_in_compose_are_the_budgeted_ones():
    s = _services()
    assert {name: str(s[name]["cpus"]) for name in budget.COMPOSE_CPUS} == {name: v for name, (v, _) in budget.COMPOSE_CPUS.items()}


def test_the_library_defaults_the_worker_relies_on_have_not_moved():
    from livekit.agents import AgentSession, APIConnectOptions
    from livekit.agents.inference.eot import base, languages
    from livekit.agents.voice import turn
    from livekit.plugins import silero
    now = {
        "streaming_endpointing_min": turn._STREAMING_ENDPOINTING_DEFAULTS["min_delay"],
        "streaming_endpointing_max": turn._STREAMING_ENDPOINTING_DEFAULTS["max_delay"],
        "eot_min_silence_ms": base.MIN_SILENCE_DURATION_MS,
        "eot_unlikely_threshold_en": languages.LOCAL_LANGUAGES["en"],
        "false_interruption_timeout": turn._INTERRUPTION_DEFAULTS["false_interruption_timeout"],
        "resume_false_interruption": turn._INTERRUPTION_DEFAULTS["resume_false_interruption"],
        "min_consecutive_speech_delay": inspect.signature(AgentSession.__init__).parameters["min_consecutive_speech_delay"].default,
        "first_retry_interval": APIConnectOptions(max_retry=1, retry_interval=1.0)._interval_for_retry(0),
        "vad_min_silence_default": inspect.signature(silero.VAD.load).parameters["min_silence_duration"].default,
    }
    assert now == {name: value for name, (value, _) in budget.LIBRARY.items()}


def test_every_reason_is_one_plain_line():
    for table in TABLES.values():
        for name, (_, reason) in table.items():
            assert reason and "\n" not in reason and "|" not in reason and chr(0x2014) not in reason and len(reason) <= 120, name


def test_the_doc_table_is_the_budget():
    text = DOC.read_text()
    sections = text.split("\n## ")[1:]
    assert [s.splitlines()[0] for s in sections][:len(TABLES)] == list(TABLES)
    for section, table in zip(sections, TABLES.values()):
        rows = [line for line in section.splitlines() if line.startswith("| `")]
        assert rows == doc_rows(table), section.splitlines()[0]
