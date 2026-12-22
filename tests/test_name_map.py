"""The name map lists every logger, scope and service name the code and compose hold."""
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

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
    assert "studio-assistant" in found["langfuse service"]  # through the collector (tracing.collector_provider)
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


def _fake_root(tmp_path, source="", compose=""):
    (tmp_path / "synapse").mkdir()
    (tmp_path / "synapse" / "m.py").write_text(source)
    (tmp_path / "deploy").mkdir()
    for rel in name_map._COMPOSE:
        (tmp_path / rel).write_text(compose)
    return tmp_path


def test_service_name_matches_quoted_and_list_forms(tmp_path):
    root = _fake_root(tmp_path, compose='  a: {environment: {OTEL_SERVICE_NAME: "zq"}}\n  env:\n    - OTEL_SERVICE_NAME=zl\n    - "OTEL_SERVICE_NAME=zm"\n  b: {OTEL_SERVICE_NAME: zp}\n')
    assert name_map.collect(root)["otel service"] == {"zq", "zl", "zm", "zp"}


def test_loggers_named_by_loop_tuple_or_constant_are_found(tmp_path):
    src = 'import logging\nNAME = "zc.logger"\nfor _n in ("za.one", "za.two"):\n    logging.getLogger(_n).setLevel(1)\n' \
          'def f():\n    for n in ["zb.one"]:\n        logging.getLogger(n)\n    logging.getLogger(NAME)\n'
    found = name_map.collect(_fake_root(tmp_path, src))["logger"]
    assert found == {"za.one", "za.two", "zb.one", "zc.logger"}


def test_third_party_loggers_are_in_the_map():
    listed = name_map.load(DOC)["logger"]
    for name in ("mem0", "qdrant_client", "httpcore", "anthropic", "openai", "livekit.agents", "dtmf-inputs"):
        assert name in listed


def test_render_where_column_matches_the_committed_doc():
    assert name_map.render(name_map.collect(ROOT)) == DOC.read_text()


def test_where_cell_shows_a_count_for_many_files():
    row = next(line for line in DOC.read_text().splitlines() if line.startswith("| logger | `synapse.console` |"))
    assert re.search(r"\d+ files in synapse/console", row) and "synapse/console/adopt.py" not in row


_METER_FORMS = {
    "from-import": "from synapse.otel import count\ncount('m', 1)\n",
    "from-import-as": "from synapse.otel import observe as obs\nobs('m', 1)\n",
    "import-as": "import synapse.otel as o\no.count('m', 1)\n",
    "from-package-as": "from synapse import otel as o\no.observe('m', 1)\n",
    "from-package": "from synapse import otel\notel.count('m', 1)\n",
}


@pytest.mark.parametrize("form", _METER_FORMS)
def test_meter_scan_resolves_imported_names(tmp_path, form):
    found = name_map.collect(_fake_root(tmp_path, _METER_FORMS[form]))["meter scope"]
    assert found == {"synapse.m"}


def test_meter_scan_ignores_unrelated_count(tmp_path):
    src = "from collections import Counter\nimport itertools\nitertools.count()\nx = [].count(1)\ncount = 3\n"
    assert name_map.collect(_fake_root(tmp_path, src))["meter scope"] == set()


def test_bridge_logger_names_are_collected(tmp_path):
    src = "from synapse import otel\nN = 'zb.const'\notel.bridge_logger('zb.lit')\notel.bridge_logger(N)\n"
    assert name_map.collect(_fake_root(tmp_path, src))["logger"] == {"zb.lit", "zb.const"}


def test_bridge_logger_with_a_computed_name_fails_loud(tmp_path):
    with pytest.raises(ValueError, match="bridge_logger"):
        name_map.collect(_fake_root(tmp_path, "from synapse import otel\notel.bridge_logger(f'x.{1}')\n"))


def test_bridge_logger_caller_name_is_listed():
    assert "uvicorn.error" in name_map.load(DOC)["logger"]
