"""Sync Claude client for evals: the worker's model, a timeout, the SDK's bounded retry, a token budget per run."""
from dataclasses import dataclass
from typing import Any

import anthropic

from synapse.providers.config import load_config
from synapse.providers.errors import ModelRejected, ModelUnavailable
from synapse.providers.factory import make_sdk

_cfg = load_config()
MODEL = _cfg.providers[_cfg.default].model  # the default entry's model; the sdk's own entry wins when it has one
MAX_TOKENS = 1024
ClaudeUnavailable = ModelUnavailable  # the name callers already catch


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
        self.budget_tokens = budget_tokens
        # the SDK does the bounded retry with backoff; nothing here retries on top of it
        self._sdk = sdk if sdk is not None else make_sdk(role)
        self.usage: dict[str, Usage] = {}
        self.used = 0
        self._largest_input = 0

    @property
    def model(self) -> str:
        resolved = getattr(self._sdk, "resolved", None)
        return resolved.model if resolved else MODEL

    @property
    def count_method(self) -> str:
        return getattr(self._sdk, "count_method", "api")

    def _call(self, fn, **kwargs) -> Any:
        try:
            return fn(**kwargs)
        except (ModelUnavailable, ModelRejected):
            raise  # the adapter has already mapped these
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
        # shortcut: the reserve uses the largest input seen so far (none before the first call), so the total can
        # overshoot the budget by up to one call's input; the live test asserts used <= budget and fails visibly if
        # so. Reserve with count_tokens per call if a run must never pass the budget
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

    def create(self, case_id: str, **kwargs) -> Any:
        self.reserve(kwargs["max_tokens"])
        r = self._call(self._sdk.messages.create, **{**kwargs, "model": self.model})
        self.record(case_id, r.usage.input_tokens, r.usage.output_tokens,
                    getattr(r.usage, "cache_read_input_tokens", 0) or 0,
                    getattr(r.usage, "cache_creation_input_tokens", 0) or 0)
        return r

    def count_tokens(self, system: str, tools: list[dict]) -> int:
        # the fixed user message keeps counts comparable between versions
        return self._call(self._sdk.messages.count_tokens, model=self.model, system=system, tools=tools,
                          messages=[{"role": "user", "content": "Hello."}]).input_tokens
