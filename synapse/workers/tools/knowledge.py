"""The search_knowledge ability: the tool and the hooks that ground and check every reply."""
from synapse.workers.ability import Made
from synapse.workers.knowledge import Grounding


def make_search_knowledge(host) -> Made:
    host.grounding = g = Grounding(host)
    return Made(Grounding.search_knowledge.__get__(g, Grounding),
                {name: getattr(g, name) for name in ("turn_start", "screened", "before_turn", "llm_node", "on_enter", "on_exit", "transcribed", "stt_closed")})
