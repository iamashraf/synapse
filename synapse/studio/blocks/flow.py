"""The flow draft check every builder editor shares (the canvas save, a chat or voice proposal, its accept, flows.read):
the strict loader, the validator against the catalogue the active tools make, and the LangGraph compile check for a
schema-2 document. Reads only. Submit adds the graph-engine rule on top (service._flow)."""
import json

from synapse.flow.connectors import ConnectorExportError, publish_catalogue
from synapse.flow.loader import FlowFormatError, load_text
from synapse.flow.model import FlowDoc, graph_only
from synapse.flow.validate import validate
from synapse.studio.blocks.common import BlockIssue


def _issue(i) -> BlockIssue:
    return BlockIssue(i.code, i.path or i.step or "", i.message)


def check(body: dict, active) -> tuple[FlowDoc | None, list[BlockIssue]]:
    """The document (None when it does not load) and its issues against `active` (an ActiveSet)."""
    try:
        doc = load_text(json.dumps(body), fmt="json")
    except (FlowFormatError, ValueError, RecursionError):
        return None, [BlockIssue("flow_format", "", "the flow does not load")]  # no parser text: it may quote the draft
    try:  # publish mode: a connector tool must be registered in TOOLS_EXPORT
        cat = publish_catalogue(active.to_flow_catalogue())
    except ConnectorExportError:
        return doc, [BlockIssue("tools_export_unreadable", "", "the tools export cannot be read, so connector tools cannot be checked")]
    issues = [_issue(i) for i in validate(doc, cat).issues]
    if graph_only(doc):  # as the publish gate: langgraph is imported only for a schema-2 document
        from synapse.workers.flow_graph import compile_check
        issues += [_issue(i) for i in compile_check(doc).errors]
    return doc, issues


def draft_issues(body: dict, active) -> list[BlockIssue]:
    return check(body, active)[1]
