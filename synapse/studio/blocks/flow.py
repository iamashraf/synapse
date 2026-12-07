"""The flow draft check every builder editor shares (the canvas save, a chat or voice proposal, its accept, flows.read):
the strict loader, then flow.gate.check (the validator, and the LangGraph compile check for a schema-2 document, as the
console canvas and the publish gate run) against the catalogue the active tools make. Reads only. Submit adds the
graph-engine rule on top (service._flow)."""
import json

from synapse.flow.connectors import ConnectorExportError, publish_catalogue
from synapse.flow.loader import FlowFormatError, load_text
from synapse.flow.gate import check as flow_check
from synapse.flow.model import FlowDoc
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
    return doc, [_issue(i) for i in flow_check(doc, cat)]


def draft_issues(body: dict, active) -> list[BlockIssue]:
    return check(body, active)[1]
