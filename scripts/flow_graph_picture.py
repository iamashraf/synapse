"""Draw the LangGraph graph compiled from a flow file, with EVERY event on its arrow (LangGraph's own drawing keeps at
most one label per pair of nodes). Usage: PYTHONPATH=. uv run --all-groups python scripts/flow_graph_picture.py FLOW.yaml OUT.html"""
import html
import sys
from pathlib import Path

from langgraph.graph import END, START

from synapse.flow.loader import load_file
from synapse.workers.flow_graph import compile_flow

# the page loads the renderer from a CDN; the flow itself is never sent anywhere
PAGE = """<!doctype html><meta charset="utf-8"><title>{title}</title>
<body style="font-family:system-ui"><h2>{title}</h2><pre class="mermaid">
{graph}
</pre><script src="https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js"
  integrity="sha384-rbtjAdnIQE/aQJGEgXrVUlMibdfTSa4PQju4HDhN3sR2PmaKFzhEafuePsl9H/9I" crossorigin="anonymous"></script>
<script>mermaid.initialize({{startOnLoad:true}})</script>
"""


def mermaid(graph) -> str:
    """Mermaid text for a compiled-from-flow StateGraph: plain edges, then one arrow per (source, target) with its events."""
    ids = {START: "begin", END: "finish"}  # `end` is a Mermaid keyword
    labels: dict[tuple[str, str], list[str]] = {}
    for source, branches in graph.branches.items():
        for branch in branches.values():
            for event, target in branch.ends.items():
                labels.setdefault((source, target), []).append(event)
    lines = ["graph TD"]
    lines += [f"  {ids.get(s, s)} --> {ids.get(t, t)}" for s, t in sorted(graph.edges)]
    lines += [f'  {ids.get(s, s)} -. "{", ".join(events)}" .-> {ids.get(t, t)}' for (s, t), events in labels.items()]
    return "\n".join(lines)


def main(flow: str, out: str) -> None:
    doc, _ = load_file(Path(flow))
    title = html.escape(f"LangGraph graph of {Path(flow).parent.name}/{Path(flow).stem}")
    Path(out).write_text(PAGE.format(title=title, graph=mermaid(compile_flow(doc))))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
