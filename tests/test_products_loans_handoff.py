"""Tutorial row 12 (CC-15), offline: on the committed main line (main_line v004 on the direct engine, a chat call) the front
door hands a products question to products_loans. The real call-state app in process, a scripted model, a scripted
knowledge service. What only a live run shows: the real model choosing the transfer, and the real knowledge index."""
import json

from fake_llm import call, say
from flow_registry_fixtures import committed_flows
from session_harness import harness
from test_knowledge_agents import ISA, QI, FakeKnowledge
from test_worker_flow import flow_now, settle_posts

from synapse.flow import lines as flow_lines
from synapse.guard import mask_display
from synapse.workers.knowledge import ProductsLoans
from synapse.workers.lines import CONTINUE, transfer_line

CARD = "4539 1488 0343 6467"
SAID = f"My card number is {CARD}"


def test_front_door_hands_a_products_question_to_products_loans_with_masked_context(tmp_path):
    root = committed_flows(tmp_path)  # HEAD's flows/, not the working copy
    line = flow_lines.resolve_line(None, root=root)
    assert (line.flow, line.version) == ("main_line", "v004")  # the committed binding the live stack serves
    masked = mask_display(SAID)
    assert CARD not in masked
    h = harness(tmp_path, engine=True, flows_root=root, verified=True, channel="chat", responses=[
        say(masked, "Thanks. What can I help with?"),
        call(QI, "transfer", target="products_loans"),
        say(CONTINUE, "The Cash ISA pays 3.10% AER [1]."),
    ])
    fk = FakeKnowledge({QI: ISA})
    h.deps.knowledge = fk.client(h.call_id, "front_door")
    h.run(SAID)
    h.run(QI)
    settle_posts(h)

    assert type(h.session.current_agent) is ProductsLoans
    assert h.record()["active"] == "products_loans" and h.record()["hops"] == 1
    assert h.engine.view.step == "products_loans" and flow_now(h)["step"] == "products_loans"
    assert transfer_line("products_loans") in h.assistant_texts()
    assert fk.calls == [(QI, "verified")]  # the specialist answered the question asked before the handoff
    assert h.assistant_texts()[-1].startswith("The Cash ISA pays 3.10% AER.")

    first = next(r for r in h.fake.requests if any((i.text_content or "").startswith("Handoff note")
                                                  for i in r.items if i.type == "message"))
    texts = [i.text_content or "" for i in first.items if i.type == "message"]
    assert masked in texts and QI in texts  # the specialist sees the caller's words, masked
    note = next(t for t in texts if t.startswith("Handoff note"))
    assert "front_door sent the caller to products_loans" in note and f"Verification tier: {h.record()['tier']}" in note
    for r in h.fake.requests:  # no model request, before or after the handoff, carries the card number
        assert CARD not in json.dumps(r.to_dict(exclude_function_call=False))
    assert CARD not in json.dumps(h.record())
