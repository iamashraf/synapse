"""A guardrail's max_passages reaches the pinned agent, and a value outside 1..6 never gets there."""
import pytest
from pydantic import ValidationError

from synapse.studio.blocks.guardrail import GuardrailDef
from synapse.workers import pinned


def test_the_pinned_agent_takes_max_passages_from_its_guardrail():
    g = GuardrailDef(name="g", title="G", screen="standard", verdict_gate="state_changing", extra_masks=[], blocked_topics=[],
                     refusal="out_of_scope", max_reply_sentences=3, escalate_on=[], knowledge={"citations": "required", "max_passages": 2})
    assert pinned.max_passages(g) == 2 and pinned.max_passages(None) is None
    assert GuardrailDef.model_validate(g.model_dump(mode="json")).knowledge.max_passages == 2
    for bad in (0, 7, "3x"):
        with pytest.raises(ValidationError):
            GuardrailDef.model_validate({**g.model_dump(mode="json"), "knowledge": {"citations": "required", "max_passages": bad}})
