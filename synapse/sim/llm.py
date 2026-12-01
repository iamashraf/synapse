"""The worker's model for a simulated call, paid from the run's one ClaudeClient budget.

Built by the same factory call agent.build_session makes (role "voice"), so the model, trust, retries and cache setting are
the worker's own. No Anthropic client is built in synapse/sim or synapse/loop."""
from synapse.evals.client import MAX_TOKENS, BudgetExceeded, ClaudeClient
from synapse.providers.factory import make_livekit_llm
from synapse.specialists import FRONT_DOOR

# a turn also makes one GET /v1/models warm-up that uses no tokens and is not counted against the budget


def BudgetedLLM(client: ClaudeClient, case_id: str, entry: str | None = None):
    """The worker's LLM with every generation reserved against, and recorded in, the run's budget. `entry`: a providers
    entry other than the voice role's own (a candidate model)."""
    model = make_livekit_llm("voice", agent=FRONT_DOOR, entry=entry)
    model.stopped = None  # BudgetExceeded: the framework may swallow the raise below; the runner reads this

    def record(m) -> None:
        if m.type == "llm_metrics":  # prompt_tokens already counts cache reads and writes
            client.record(case_id, m.prompt_tokens, m.completion_tokens)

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
