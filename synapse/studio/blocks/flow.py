"""The flow draft check every builder editor shares (the canvas save, a chat or voice proposal, its accept, flows.read):
the strict loader, then flow.gate.check (the validator, and the LangGraph compile check for a schema-2 document, as the
console canvas and the publish gate run) against the catalogue the active tools make. Reads only. Submit adds the
graph-engine rule on top (service._flow). Call targets resolve through flow.store.call_targets: the studio's active flows,
then the flows/ registry publish uses."""
import json

from synapse.flow.connectors import ConnectorExportError, publish_catalogue
from synapse.flow.loader import FlowFormatError, load_text
from synapse.flow.gate import check as flow_check
from synapse.flow.model import FlowDoc
from synapse.flow.store import FLOWS_ROOT, CallTargetDamaged, call_targets
from synapse.studio.blocks.common import BlockIssue


def _issue(i) -> BlockIssue:
    return BlockIssue(i.code, i.path or i.step or "", i.message)


def targets(store, root=FLOWS_ROOT):
    """The call-target resolver for a studio store: its active flow bodies, then the flows/ registry."""
    def body(flow: str):
        v = store.active_version("flow", flow)
        return v.body if v else None
    return call_targets(body, root)


def check(body: dict, active, flows=None) -> tuple[FlowDoc | None, list[BlockIssue]]:
    """The document (None when it does not load) and its issues against `active` (an ActiveSet); `flows` resolves call
    targets (targets()), None checks call steps within this document only."""
    try:
        doc = load_text(json.dumps(body), fmt="json")
    except (FlowFormatError, ValueError, RecursionError):
        return None, [BlockIssue("flow_format", "", "the flow does not load")]  # no parser text: it may quote the draft
    try:  # publish mode: a connector tool must be registered in TOOLS_EXPORT
        cat = publish_catalogue(active.to_flow_catalogue())
    except ConnectorExportError:
        return doc, [BlockIssue("tools_export_unreadable", "", "the tools export cannot be read, so connector tools cannot be checked")]
    try:
        return doc, [_issue(i) for i in flow_check(doc, cat, flows=flows)]
    except CallTargetDamaged:
        return doc, [BlockIssue("call_target_damaged", "", "a flow this one calls cannot be read, so its call steps cannot be checked")]
