"""lines: phone lines bound to a published flow version, made through the console's own routes (create, then rebind)."""
import json

from .core import Construct, Ctx, Item

BINDABLE = ("active", "retired")  # the console binds only these; a candidate is published first


def _wanted(ctx: Ctx) -> list[dict]:
    pack = ctx.pack_dir("sample-bank")
    if pack is None:
        return []
    return json.loads((pack / "lines.json").read_text())["lines"]


def plan(ctx: Ctx) -> list[Item]:
    api = ctx.console()
    live = {x["id"]: x for x in api.call("GET", "/api/lines")["items"]}
    states = {(f["name"], v["version"]): v["state"] for f in api.call("GET", "/api/flows")["items"] for v in f["versions"]}
    numbers = {x["number"]: x["id"] for x in live.values() if x["number"]}
    items = []
    for want in _wanted(ctx):
        label, at = f"line/{want['id']}", f"{want['flow']}@{want['version']}"
        have = live.get(want["id"])
        if states.get((want["flow"], want["version"])) not in BINDABLE:
            items.append(Item(label, "invalid", f"{at} is not published: publish it first (python -m synapse.flow publish {want['flow']} {want['version']} --reason ...)"))
        elif have is None and numbers.get(want.get("number"), want["id"]) != want["id"]:
            items.append(Item(label, "skipped-foreign", f"number {want['number']} is on line {numbers[want['number']]}"))
        elif have is None:
            items.append(Item(label, "create", at, (want, None)))
        elif (have["flow"], have["version"]) != (want["flow"], want["version"]):
            items.append(Item(label, "update", f"{have['flow']}@{have['version']} to {at}", (want, have)))
        else:
            items.append(Item(label, "unchanged"))
    items += [Item(f"line/{i}", "extra", "not in the file") for i in live if i not in {w["id"] for w in _wanted(ctx)}]
    return items


def apply(ctx: Ctx, item: Item) -> None:
    want, have = item.data
    api = ctx.console()
    if have is None:
        api.call("POST", "/api/lines", {"id": want["id"], "label": want["label"], "number": want.get("number"), "flow": want["flow"],
                                        "version": want["version"], "test_only": want["exposure"] == "test_only"}, ok=(200, 201))
    else:
        api.call("POST", f"/api/lines/{want['id']}/bind", {"flow": want["flow"], "version": want["version"],
                                                           "expected": {"flow": have["flow"], "version": have["version"]}})


CONSTRUCT = Construct("lines", "S", "phone lines bound to published flow versions", plan, apply, needs_console=True)
