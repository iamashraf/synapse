"""The name map lists every logger, scope and service name the code and compose hold."""
import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "ref-name-map.md"
_spec = importlib.util.spec_from_file_location("name_map", ROOT / "scripts" / "name_map.py")
name_map = importlib.util.module_from_spec(_spec)
sys.modules["name_map"] = name_map
_spec.loader.exec_module(name_map)


def _missing(kinds: tuple[str, ...]) -> dict[str, set[str]]:
    listed = name_map.load(DOC)
    found = name_map.collect(ROOT)
    return {k: found[k] - set(listed.get(k, {})) for k in kinds if found[k] - set(listed.get(k, {}))}


def test_collect_finds_known_names():
    found = name_map.collect(ROOT)
    assert "synapse.callstate" in found["logger"]
    assert "synapse.moments" in found["tracer scope"]
    assert "synapse.otel" in found["meter scope"]
    assert "synapse-worker-main" in found["langfuse service"]
    assert "callstate" in found["otel service"]


def test_every_hard_coded_logger_is_listed():
    assert not _missing(("logger",))


def test_every_tracer_and_meter_scope_is_listed():
    assert not _missing(("tracer scope", "meter scope"))


def test_every_service_name_is_listed():
    assert not _missing(("langfuse service", "otel service"))


def test_no_listed_name_is_stale():
    found = name_map.collect(ROOT)
    stale = {k: set(v) - found.get(k, set()) for k, v in name_map.load(DOC).items()}
    assert not {k: v for k, v in stale.items() if v}


def test_render_applies_the_longest_prefix(tmp_path):
    text = name_map.render(
        {"logger": {"synapse.callstate", "synapse.callstate.story", "synapse.flow"}},
        {"synapse.callstate": "synapse.state.callstate", "synapse.callstate.story": "synapse.state.story"},
    )
    path = tmp_path / "map.md"
    path.write_text(text)
    assert name_map.load(path)["logger"] == {
        "synapse.callstate": "synapse.state.callstate",
        "synapse.callstate.story": "synapse.state.story",
        "synapse.flow": "synapse.flow",
    }


def test_check_passes_on_the_committed_doc():
    run = subprocess.run([sys.executable, str(ROOT / "scripts" / "name_map.py"), "--check"], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
