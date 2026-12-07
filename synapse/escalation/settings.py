"""Routing settings: validate one document and list what changed. Errors name the field and never echo input."""
import re
from dataclasses import dataclass

from synapse import specialists

from .hours import check_tz, parse_hours
from .model import SKILLS, Queue

_QID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_NAME = re.compile(r"^[A-Za-z0-9 .'-]{1,40}$")
_INTS = {"priority": (0, 9), "ring_s": (5, 120), "max_wait_s": (10, 900), "sl_target_s": (5, 300),
         "wrapup_s": (30, 600)}
_KEYS = {"qid", "name", "skills", "hours", "tz", *_INTS}


class RoutingError(ValueError):
    pass


@dataclass(frozen=True)
class RoutingDoc:
    queues: tuple[Queue, ...]
    queue_map: dict
    skill_fallback_s: int


@dataclass(frozen=True)
class Change:
    field: str
    old: object
    new: object


def _int(v, lo: int, hi: int, field: str) -> int:
    if type(v) is not int or not lo <= v <= hi:
        raise RoutingError(f"{field}: must be a whole number from {lo} to {hi}")
    return v


def _queue(i: int, raw) -> Queue:
    at = f"queues[{i}]"
    if not isinstance(raw, dict) or set(raw) != _KEYS:
        raise RoutingError(f"{at}: wrong set of fields")
    if not isinstance(raw["qid"], str) or not _QID.match(raw["qid"]):
        raise RoutingError(f"{at}.qid: lower-case letters, digits and dashes, starting with a letter, up to 32")
    if not isinstance(raw["name"], str) or not _NAME.match(raw["name"]):
        raise RoutingError(f"{at}.name: 1 to 40 letters, digits, spaces and . ' -")
    skills = raw["skills"]
    if not isinstance(skills, list) or not all(isinstance(s, str) and s in SKILLS for s in skills):
        raise RoutingError(f"{at}.skills: must be a list of known skills")
    nums = {k: _int(raw[k], lo, hi, f"{at}.{k}") for k, (lo, hi) in _INTS.items()}
    try:
        parse_hours(raw["hours"])
    except ValueError:
        raise RoutingError(f"{at}.hours: not a valid hours document") from None
    try:
        check_tz(raw["tz"])
    except (ValueError, TypeError):
        raise RoutingError(f"{at}.tz: unknown time zone") from None
    return Queue(raw["qid"], raw["name"], tuple(dict.fromkeys(skills)), nums["priority"], nums["ring_s"],
                 nums["max_wait_s"], nums["sl_target_s"], nums["wrapup_s"], raw["hours"], raw["tz"], "", 0.0)


def validate_routing(doc: dict) -> RoutingDoc:
    if not isinstance(doc, dict) or set(doc) != {"queues", "queue_map", "skill_fallback_s"}:
        raise RoutingError("document: wrong set of fields")
    raw = doc["queues"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= 8:
        raise RoutingError("queues: from 1 to 8 queues")
    queues = tuple(_queue(i, q) for i, q in enumerate(raw))
    if len({q.qid for q in queues}) != len(queues):
        raise RoutingError("queues: qid must be unique")
    fallback = _int(doc["skill_fallback_s"], 0, 900, "skill_fallback_s")
    qmap = doc["queue_map"]
    need = {"front_door"} | set(specialists.names())
    if not isinstance(qmap, dict) or set(qmap) != need:
        raise RoutingError("queue_map: must cover the Welcome agent and every specialist, and nothing else")
    if not all(isinstance(v, str) and v in {q.qid for q in queues} for v in qmap.values()):
        raise RoutingError("queue_map: must point at an existing queue")
    return RoutingDoc(queues, dict(qmap), fallback)


def diff(old: RoutingDoc, new: RoutingDoc) -> list[Change]:
    out: list[Change] = []
    o, n = {q.qid: q for q in old.queues}, {q.qid: q for q in new.queues}
    for qid in n.keys() - o.keys():
        out.append(Change(f"queue.{qid}", None, "added"))
    for qid in o.keys() - n.keys():
        out.append(Change(f"queue.{qid}", "present", None))
    for qid in o.keys() & n.keys():
        for f in ("name", "skills", "hours", "tz", *_INTS):
            if getattr(o[qid], f) != getattr(n[qid], f):
                out.append(Change(f"queue.{qid}.{f}", getattr(o[qid], f), getattr(n[qid], f)))
    for agent in old.queue_map.keys() | new.queue_map.keys():
        if old.queue_map.get(agent) != new.queue_map.get(agent):
            out.append(Change(f"queue_map.{agent}", old.queue_map.get(agent), new.queue_map.get(agent)))
    if old.skill_fallback_s != new.skill_fallback_s:
        out.append(Change("skill_fallback_s", old.skill_fallback_s, new.skill_fallback_s))
    return out
