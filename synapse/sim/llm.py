"""The worker's model for a simulated call, paid from the run's one ClaudeClient budget.

Built by the same factory call agent.build_session makes (role "voice"), so the model, trust, retries and cache setting are
the worker's own. No Anthropic client is built in synapse/sim or synapse/loop."""
from livekit.agents.metrics import LLMMetrics
from synapse.evals.client import MAX_TOKENS, BudgetExceeded, ClaudeClient
from synapse.providers.factory import make_livekit_llm


def budgeted_llm(client: ClaudeClient, case_id: str, entry: str | None = None):
    """The worker's LLM with every generation reserved against, and recorded in, the run's budget. `entry`: a providers
    entry other than the voice role's own (a candidate model)."""
    model = make_livekit_llm("voice", entry=entry)
    model.stopped = None

    def record(m) -> None:
        if isinstance(m, LLMMetrics):
            cached, created = m.prompt_cached_tokens or 0, m.cache_creation_tokens or 0
            client.record(case_id, max(0, m.prompt_tokens - cached - created), m.completion_tokens, cached, created)
            client.ledger.record_llm_metrics(case_id, m, model.model, role="voice", run_id=case_id,
                                         entry=getattr(model, "synapse_entries", {}).get(m.label, ""), prefix_sha=None)  # no agent exists when the model is built, so no prefix to hash; the run's cost counts the agent model, cache split kept

    model.on("metrics_collected", record)
    chat = model.chat

    def budgeted_chat(*a, **kw):
        try:
            client.reserve(MAX_TOKENS)
        except BudgetExceeded as e:
            model.stopped = e
            raise
        return chat(*a, **kw)

    model.chat = budgeted_chat
    return model
