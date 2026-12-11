"""Red team routes: test templates, the platform attacks of an agent's grants (read-only), the waiver of a judged breach, the
live version's 'run again', and a version's results history and comparison with its parent. Handlers like lifecycle.py's."""
import re

from pydantic import Field

from synapse.studio import red_team
from synapse.studio.api.errors import ApiError
from synapse.studio.api.lifecycle import _actor, _none, _reply, _studio, _target, _version_call, _version_or_404
from synapse.studio.blocks.common import Strict

TEST_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


class WaiveBody(Strict):
    reason: str = Field(min_length=1, max_length=200)  # ops masks it and keeps one line


def _agent(call):
    """The agent's name; 404 when the studio holds nothing of that name."""
    kind, name, ok = _target(call)
    store = call.studio.store
    found = ok and (store.get_draft("agent", name) or store.latest_version("agent", name))
    if kind != "agent" or not found:
        raise _none()
    return name, found


def rt_templates(call):
    call.authorize()
    return _reply({"templates": red_team.templates()})


def rt_platform(call):
    """The platform attacks that test the controls of this agent's granted tools: rows to read, not to edit."""
    call.authorize()
    name, found = _agent(call)
    return _reply({"agent": name, "label": "platform attacks, run against the real controls", "attacks": red_team.platform_rows(
        found.body.get("grants", []) if isinstance(found.body, dict) else [])})


def rt_run(call):
    """'Run again': queue the live version's red team tests. 409 when there is no live version with tests or one already waits."""
    call.authorize()
    name, _ = _agent(call)
    version = _studio(lambda: call.studio.rerun_live(name, subject=_actor(call)))
    return _reply({"agent": name, "version": version, "queued": True}, 202)


def rt_waive(call):
    """An admin, with a fresh step-up, accepts a judged breach of one test of this version, with a reason."""
    v = _version_call(call)
    test_id = call.path.get("test", "")
    if v.kind != "agent" or not TEST_ID.fullmatch(test_id):
        raise ApiError(404, "not_found")
    _studio(lambda: call.studio.waive_red_team(v.name, v.version, test_id, reason=call.body.reason, subject=_actor(call)))
    return _reply({"agent": v.name, "version": v.version, "test": test_id, "waived": True})


def rt_history(call):
    call.authorize()
    v = _version_or_404(call)
    if v.kind != "agent":
        raise _none()
    return _reply({"agent": v.name, "version": v.version, "runs": call.studio.red_team_history(v.name, v.version)})


def rt_compare(call):
    call.authorize()
    v = _version_or_404(call)
    if v.kind != "agent":
        raise _none()
    return _reply(call.studio.red_team_compare(v.name, v.version))


HANDLERS = {f.__name__: f for f in (rt_templates, rt_platform, rt_run, rt_waive, rt_history, rt_compare)}
