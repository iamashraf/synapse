import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("langgraph")

from synapse.flow.loader import load_file
from synapse.workers.flow_graph import compile_flow

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("flow_graph_picture", ROOT / "scripts/flow_graph_picture.py")
picture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(picture)


def test_every_declared_event_is_drawn_on_its_arrow():
    doc, _ = load_file(ROOT / "flows/lost_card_line/v002.yaml")
    drawn = {}
    for line in picture.mermaid(compile_flow(doc)).splitlines():
        if "-." in line:
            source, rest = line.strip().split(' -. "')
            events, target = rest.split('" .-> ')
            drawn[source, target] = set(events.split(", "))
    for step_id, step in doc.steps.items():
        for event, to in step.on.items():
            source = f"{step_id}__wait" if f"{step_id}__wait" in compile_flow(doc).nodes else f"{step_id}__enter"
            assert event in drawn[source, f"{to}__enter"], (step_id, event)
