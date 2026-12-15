"""escalation: the queues, the front door's queue and the skill fallback (one document), then the routing mode, through the console's routes."""
import json

from .core import Construct, Ctx, Item

DOC = ("queues", "queue_map", "skill_fallback_s")
APP_QUEUE = "default"


def _wanted(ctx: Ctx) -> dict:
    pack = ctx.pack_dir("sample-bank")
    return {} if pack is None else json.loads((pack / "escalation.json").read_text())


def _norm(doc: dict) -> dict:
    return {**doc, "queues": sorted(doc["queues"], key=lambda q: q["qid"])}  # the store lists by qid


def plan(ctx: Ctx) -> list[Item]:
    want = _wanted(ctx)
    if not want:
        return []
    api = ctx.console()
    doc = {k: want[k] for k in DOC}
    live = api.call("GET", "/api/routing")
    # callstate adds the demo's "default" queue at every start (a transfer needs somewhere to go): the pack neither lists nor removes it
    doc["queues"] = [*doc["queues"], *(q for q in live["queues"] if q["qid"] == APP_QUEUE and all(w["qid"] != APP_QUEUE for w in doc["queues"]))]
    items = [Item("routing/queues", "unchanged" if _norm(live) == _norm(doc) else "update" if live["queues"] else "create",
                  f"{len(doc['queues'])} queues", ("doc", doc))]
    if "routing_mode" in want:
        have = api.call("GET", "/api/routing/mode")
        items.append(Item("routing/mode", "unchanged" if have["mode"] == want["routing_mode"] else "update",
                          f"mode {have['mode']} to {want['routing_mode']}", ("mode", want["routing_mode"], have["version"])))
    return items


def apply(ctx: Ctx, item: Item) -> None:
    kind, *data = item.data
    if kind == "doc":
        ctx.console().call("PUT", "/api/routing", data[0])
    else:
        ctx.console().call("PUT", "/api/routing/mode", {"mode": data[0], "version": data[1]})


CONSTRUCT = Construct("escalation", "S", "escalation queues and routing mode", plan, apply, needs_console=True)
