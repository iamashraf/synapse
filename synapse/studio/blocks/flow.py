"""The flow draft check every builder editor shares (the canvas save, a chat or voice proposal, its accept, flows.read):
the strict loader, then flow.gate.check (the validator, and the LangGraph compile check, as the
console canvas and the publish gate run) against the catalogue the active tools make. Reads only. Submit adds the
graph-engine rule on top (service._flow). Call targets resolve through flow.store.call_targets: the studio's active flows,
then the flows/ registry publish uses."""
import json

from pydantic import ValidationError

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


_TOP = frozenset(f.alias or n for n, f in FlowDoc.model_fields.items())


def _quotes_input(err) -> bool:
    said = (err.get("input"), (err.get("ctx") or {}).get("tag"))  # a union_tag_invalid msg quotes ctx.tag, not the input
    return any(isinstance(s, str) and s != "" and s in err["msg"] for s in said)


def _format_issues(body) -> list[BlockIssue]:
    """Why a body does not load, so its author can fix it in one try, without quoting the draft: a msg that quotes its input
    (a union tag) gives way to its error type, and the path is only a top-level field name (dict and extra keys are draft text)."""
    try:
        FlowDoc.model_validate(body)
    except ValidationError as e:
        found = {(str(err["loc"][0]) if err["loc"] and err["loc"][0] in _TOP else "", err["type"] if _quotes_input(err) else err["msg"])
                 for err in e.errors()}
        return [BlockIssue("flow_format", path, f"the flow does not load: {msg}") for path, msg in sorted(found)[:5]]
    except (ValueError, RecursionError):
        pass
    return [BlockIssue("flow_format", "", "the flow does not load")]


def check(body: dict, active, flows=None) -> tuple[FlowDoc | None, list[BlockIssue]]:
    """The document (None when it does not load) and its issues against `active` (an ActiveSet); `flows` resolves call
    targets (targets()), None checks call steps within this document only."""
    try:
        doc = load_text(json.dumps(body), fmt="json")
    except (FlowFormatError, ValueError, RecursionError):
        return None, _format_issues(body)
    try:  # publish mode: a connector tool must be registered in TOOLS_EXPORT
        cat = publish_catalogue(active.to_flow_catalogue())
    except ConnectorExportError:
        return doc, [BlockIssue("tools_export_unreadable", "", "the tools export cannot be read, so connector tools cannot be checked")]
    try:
        return doc, [_issue(i) for i in flow_check(doc, cat, flows=flows)]
    except CallTargetDamaged:
        return doc, [BlockIssue("call_target_damaged", "", "a flow this one calls cannot be read, so its call steps cannot be checked")]
