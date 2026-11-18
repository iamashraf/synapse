"""The worker's model for a simulated call, paid from the run's one ClaudeClient budget.

Built the way agent.build_session builds the worker's model. The only Anthropic client in synapse/sim or synapse/loop."""
import anthropic as anthropic_sdk

from livekit.plugins import anthropic
from synapse.evals.client import MAX_TOKENS, MODEL, BudgetExceeded, ClaudeClient
from synapse.tls.files import public_context

# no SDK retries: the framework's own (the runner passes agent.LLM_CONN) bound a turn's requests to 2 generations. A turn
# also makes one GET /v1/models warm-up that uses no tokens and is not counted against the budget
TIMEOUT_S, RETRIES = 30.0, 0


class BudgetedLLM(anthropic.LLM):
    def __init__(self, client: ClaudeClient, case_id: str):
        super().__init__(model=MODEL, max_tokens=MAX_TOKENS,
                         client=anthropic_sdk.AsyncAnthropic(
                             timeout=TIMEOUT_S, max_retries=RETRIES,
                             http_client=anthropic_sdk.DefaultAsyncHttpxClient(verify=public_context())),
                         api_key="unused-profile-auth")
        self._budget, self._case_id = client, case_id
        self.stopped: BudgetExceeded | None = None  # the framework may swallow the raise below; the runner reads this
        self.on("metrics_collected", self._record)

    def _record(self, m) -> None:
        if m.type == "llm_metrics":  # prompt_tokens already counts cache reads and writes
            self._budget.record(self._case_id, m.prompt_tokens, m.completion_tokens)

    def chat(self, **kw):
        try:
            self._budget.reserve(MAX_TOKENS)
        except BudgetExceeded as e:
            self.stopped = e
            raise
        return super().chat(**kw)
