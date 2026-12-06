"""The node-and-edge view of a flow, for the console and the studio canvas. A pure projection of the document:
`from_graph_view` is its inverse and goes through the strict loader, so it cannot build what the loader refuses."""
import json

from synapse.flow.loader import FlowFormatError, load_text
from synapse.flow.model import FlowDoc

_HEADER = ("schema", "flow", "description", "start")
_VIEW_KEYS = frozenset((*_HEADER, "state", "nodes", "edges"))
_EDGE_KEYS = frozenset(("from", "event", "to"))
_EDGE_OPTIONAL = frozenset(("line",))


def graph_view(doc: FlowDoc) -> dict:
    """JSON-safe. A node carries its id, type and every other step field, so nothing but `on` is lost."""
    nodes = [{"id": sid, **step.model_dump(mode="json", exclude={"on", "lines"})} for sid, step in doc.steps.items()]
    edges = [{"from": sid, "event": event, "to": target, **({"line": step.lines[event]} if event in step.lines else {})}
             for sid, step in doc.steps.items() for event, target in step.on.items()]
    state = {"state": {k: v.model_dump(mode="json") for k, v in doc.state.items()}} if doc.state else {}  # schema 2 only
    return {"schema": doc.schema_, "flow": doc.flow, "description": doc.description, "start": doc.start, **state,
            "nodes": nodes, "edges": edges}


def body_of(doc: FlowDoc) -> dict:
    """The stored body: only what differs from the model's defaults, so a save with no edit writes back the body it read.
    The hash form (`loader.canonical`) still materialises every default."""
    return doc.model_dump(mode="json", exclude_defaults=True)


def from_graph_view(view: dict) -> FlowDoc:
    if not isinstance(view, dict) or set(view) - _VIEW_KEYS or not set(_HEADER) <= set(view):
        raise FlowFormatError("graph_view: the view must hold exactly schema, flow, description, start, nodes and edges, "
                              "and may hold state")
    nodes, edges = view.get("nodes", []), view.get("edges", [])
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise FlowFormatError("graph_view: nodes and edges must be lists")
    steps: dict[str, dict] = {}
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("id"), str):
            raise FlowFormatError("graph_view: every node needs a string id")
        if node["id"] in steps:
            raise FlowFormatError("graph_view: duplicate node id")
        if "on" in node or "lines" in node:
            raise FlowFormatError("graph_view: a node cannot hold on or lines; its transitions are the edges")
        steps[node["id"]] = {**{k: v for k, v in node.items() if k != "id"}, "on": {}}
    for edge in edges:
        if not isinstance(edge, dict) or not _EDGE_KEYS <= set(edge) <= _EDGE_KEYS | _EDGE_OPTIONAL:
            raise FlowFormatError("graph_view: every edge must hold from, event and to, and may hold line")
        src = steps.get(edge["from"]) if isinstance(edge["from"], str) else None
        if src is None:
            raise FlowFormatError("graph_view: an edge starts at a node that does not exist")
        if not isinstance(edge["event"], str) or edge["event"] in src["on"]:
            raise FlowFormatError("graph_view: an edge event must be a string, and one per node")
        src["on"][edge["event"]] = edge["to"]
        if "line" in edge:
            if not isinstance(edge["line"], str):
                raise FlowFormatError("graph_view: an edge line must be a string")
            src.setdefault("lines", {})[edge["event"]] = edge["line"]
    try:
        text = json.dumps({**{k: view[k] for k in _HEADER}, **({"state": view["state"]} if "state" in view else {}),
                           "steps": steps})
    except (TypeError, ValueError):
        raise FlowFormatError("graph_view: the view is not plain JSON data") from None
    return load_text(text, fmt="json")
