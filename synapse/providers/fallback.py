"""LiveKit's FallbackAdapter with one guard: no switch while a state-changing confirmation is pending."""
import json
import logging
from collections.abc import Callable

from livekit.agents.llm import FallbackAdapter
from opentelemetry import trace

log = logging.getLogger(__name__)


class GuardedFallback(FallbackAdapter):
    """Tries the next entry only when the earlier one failed before any chunk was sent (the library's own rule with
    retry_on_chunk_sent False): a turn the caller may have heard is never replayed. While `pinned()` is true the primary
    answers alone, so a read-back and its confirmation never straddle two models. A switch logs entry names only."""

    def __init__(self, llms, *, names: list[str], role: str, attempt_timeout: float, pinned: Callable[[], bool]):
        super().__init__(llms, attempt_timeout=attempt_timeout, max_retry_per_llm=0, retry_on_chunk_sent=False, sticky=False)
        self._names, self._role, self._pinned = names, role, pinned
        self.on("llm_availability_changed", self._switched)

    def _name_of(self, instance) -> str:
        return self._names[self._llm_instances.index(instance)]

    def _switched(self, ev) -> None:
        if ev.available:
            return
        line = {"event": "llm_fallback", "role": self._role, "from": self._name_of(ev.llm), "to": self._name_of(self._next_instance())}
        log.info(json.dumps(line))
        trace.get_current_span().set_attribute("synapse.llm_fallback", f"{line['from']}->{line['to']}")

    def chat(self, **kw):
        if self._pinned():
            return self._llm_instances[0].chat(**kw)
        return super().chat(**kw)
