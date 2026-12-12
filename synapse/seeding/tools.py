"""console-tools: connector-backed tools, moved draft -> approved -> canary -> active through the console's own routes."""
import json

from .core import Construct, Ctx, Item
from .client import ConsoleClient

ORDER = ("draft", "approved", "canary", "active")
VERB = {"approved": "approve", "canary": "canary", "active": "activate"}  # the route that moves a tool INTO each state


def _wanted(ctx: Ctx) -> list[dict]:
    pack = ctx.pack_dir("sample-bank")
    if pack is None:
        return []
    return json.loads((pack / "tools.json").read_text())["tools"]


def plan(ctx: Ctx) -> list[Item]:
    live = {t["name"]: t for t in ctx.console().call("GET", "/api/tools")["items"]}
    items = []
    for want in _wanted(ctx):
        have = live.get(want["name"])
        if have is None:
            items.append(Item(f"tool/{want['name']}", "create", f"on {want['connector']}", (want, "draft")))
        elif (have["connector"], have["title"]) != (want["connector"], want["title"]):
            items.append(Item(f"tool/{want['name']}", "skipped-foreign", "same name, another connector or title: the console cannot edit a tool"))
        elif have["state"] != "active":
            items.append(Item(f"tool/{want['name']}", "update", f"{have['state']} to active", (want, have["state"])))
        else:
            items.append(Item(f"tool/{want['name']}", "unchanged"))
    return items


def apply(ctx: Ctx, item: Item) -> None:
    want, state = item.data
    api: ConsoleClient = ctx.console()
    if item.action == "create":
        api.call("POST", "/api/tools", {k: want[k] for k in ("name", "title", "connector")}, ok=(201,))
    for to in ORDER[ORDER.index(state) + 1:]:
        api.call("POST", f"/api/tools/{want['name']}/{VERB[to]}")


CONSTRUCT = Construct("console-tools", "S", "connector-backed tools, active", plan, apply, requires=("connectors",), needs_console=True)
