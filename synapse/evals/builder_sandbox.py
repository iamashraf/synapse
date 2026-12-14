"""A throwaway studio seeded from the seed folder, behind the LocalPort the builder assistant's worker calls. The studio_assistant
prompt checks answer the assistant's tools through it, so a check reads what a chat with a freshly seeded studio would read."""
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ADMIN = "adm-checks"


class _Discard:
    """The audit writer: the sandbox and its rows are thrown away after the run."""
    service = "studio"

    def write(self, event) -> None:
        pass


@dataclass(frozen=True)
class Builder:
    port: Any  # assistant.worker.LocalPort
    session: Callable[[], str]  # a new admin session: each case starts its own chat


@contextmanager
def builder_sandbox() -> Iterator[Builder]:
    from synapse.studio import seed
    from synapse.studio.assistant.staging import Staging
    from synapse.studio.assistant.store import AssistantStore
    from synapse.studio.assistant.worker import LocalPort
    from synapse.studio.service import make_draft_checks, make_studio
    from synapse.studio.store import Store

    with tempfile.TemporaryDirectory(prefix="builder_checks_") as d:
        store = Store(Path(d) / "studio.db")
        try:
            chain, roles = _Discard(), lambda user: "admin"
            studio = make_studio(store, chain, {}, None)  # no switches: the seed's gates run here, with no model eval
            seed.seed_sensitivity(studio)  # as `python -m synapse.studio.seed`: the caller-data policy, then the agents
            seed.seed(studio)
            assistant = AssistantStore(store)
            staging = Staging(studio, assistant, chain, roles=roles, checks=make_draft_checks(store))
            opened: list[str] = []

            def session() -> str:  # the last case's chat is closed first: an admin may hold only a few open sessions
                for sid in opened:
                    assistant.set_status(sid, "closed")
                opened[:] = [assistant.create_session(ADMIN, "admin").id]
                return opened[0]
            yield Builder(LocalPort(studio, assistant, chain, staging, roles=roles), session)
        finally:
            store.close()
