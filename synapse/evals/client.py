"""Sync Claude client for evals: the worker's model, a timeout, the SDK's bounded retry, a token budget per run."""
import time
from dataclasses import dataclass
from typing import Any

import anthropic

from synapse.providers.batch import run_batch
from synapse.providers.config import ConfigError, load_config
from synapse.providers.errors import ModelRejected, ModelUnavailable
from synapse.providers.factory import make_sdk

try:
    _cfg = load_config()
    MODEL = _cfg.providers[_cfg.default].model
except ConfigError:
    # a broken providers file raises ConfigError at make_sdk and check_providers, not at import
    MODEL = "unconfigured"
MAX_TOKENS = 1024
ClaudeUnavailable = ModelUnavailable


class BudgetExceeded(Exception):
    pass


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0


class ClaudeClient:
    def __init__(self, budget_tokens: int, sdk: Any = None, *, role: str = "eval.judge"):
        from synapse.usage import UsageLedger  # lazy: usage imports MODEL from here
        self.budget_tokens = budget_tokens
        self.role = role
        self.ledger = UsageLedger()  # this client's tokens and cost by role label, never text
        # the SDK does the bounded retry with backoff; nothing here retries on top of it
        self._sdk = sdk if sdk is not None else make_sdk(role)
        self.usage: dict[str, Usage] = {}
        self.used = 0
        self.requests = 0  # every request sent to the model, counting token counts and retries' first try
        self._largest_input = 0

    @property
    def resolved(self):
        return getattr(self._sdk, "resolved", None)

    @property
    def model(self) -> str:
        return self.resolved.model if self.resolved else MODEL

    def _label(self, judge: bool) -> str:
        return self.role

    def _target(self, judge: bool) -> Any:
        """The SDK this call goes to. One here; regate's client sends the judge's forced-tool calls to another."""
        return self._sdk

    @property
    def count_method(self) -> str:
        return getattr(self._sdk, "count_method", "api")

    def _call(self, fn, **kwargs) -> Any:
        self.requests += 1
        try:
            return fn(**kwargs)
        except (ModelUnavailable, ModelRejected):
            raise
        except (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError) as e:
            raise ClaudeUnavailable(type(e).__name__) from None  # never the response body
        except anthropic.APIStatusError as e:
            if e.status_code >= 500:
                raise ClaudeUnavailable(type(e).__name__) from None
            raise  # 4xx: a harness bug or a bad request stops the run; it is never an outage

    @property
    def remaining(self) -> int:
        return self.budget_tokens - self.used

    def reserve(self, max_tokens: int) -> None:
        if self.used + max_tokens + self._largest_input > self.budget_tokens:
            raise BudgetExceeded(f"{self.used} of {self.budget_tokens} tokens used")

    def record(self, case_id: str, input_tokens: int, output_tokens: int, cache_read: int = 0,
               cache_creation: int = 0) -> None:
        u = self.usage.setdefault(case_id, Usage())
        u.input_tokens += input_tokens
        u.cache_read_tokens += cache_read
        u.cache_creation_tokens += cache_creation
        u.output_tokens += output_tokens
        total_in = input_tokens + cache_read + cache_creation
        self.used += total_in + output_tokens
        self._largest_input = max(self._largest_input, total_in)

    def create(self, case_id: str, *, judge: bool = False, **kwargs) -> Any:
        """`judge` marks the judge's forced-tool call, which a split client sends to the judge's SDK."""
        self.reserve(kwargs["max_tokens"])
        target = self._target(judge)
        r = self._call(target.messages.create, **{**kwargs, "model": self.model})
        self.ledger.record_sdk(self._label(judge), r.usage, getattr(getattr(target, "resolved", None), "model", self.model))
        self.record(case_id, r.usage.input_tokens, r.usage.output_tokens,
                    getattr(r.usage, "cache_read_input_tokens", 0) or 0,
                    getattr(r.usage, "cache_creation_input_tokens", 0) or 0)
        return r

    @property
    def can_batch(self) -> bool:
        return bool(self.resolved and self.resolved.capabilities.has("batch"))

    def create_batch(self, requests: dict[str, dict]) -> dict[str, Any]:
        """create for many independent requests at once: custom_id to the reply, or to the ClaudeUnavailable that item got.
        Billed to the budget and the ledger like create (the ledger prices a batch at the list rate)."""
        self.reserve(sum(kw["max_tokens"] for kw in requests.values()))
        self.requests += 1
        started = time.perf_counter()
        out = run_batch(self._sdk.batches, {cid: self._sdk.batch_params(kw) for cid, kw in requests.items()})
        for cid, r in out.items():
            if not isinstance(r, Exception):
                self.ledger.record_sdk(self._label(requests[cid]), r.usage, self.model, time.perf_counter() - started)
                self.record(cid, r.usage.input_tokens, r.usage.output_tokens,
                            getattr(r.usage, "cache_read_input_tokens", 0) or 0,
                            getattr(r.usage, "cache_creation_input_tokens", 0) or 0)
        return out

    def count_tokens(self, system: str, tools: list[dict]) -> int:
        # the fixed user message keeps counts comparable between versions
        return self._call(self._sdk.messages.count_tokens, model=self.model, system=system, tools=tools,
                          messages=[{"role": "user", "content": "Hello."}]).input_tokens
