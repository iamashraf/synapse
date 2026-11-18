"""Preflight steps for publish-and-bind: a changed flow goes canvas -> gateway -> flows folder -> call-state reload -> next call.

The change: the draft starts at step lost_card instead of front, so the next call reports the new version AND a different first step.
Every step is PASS / FAIL / NOT YET (a 404/405 route names its owner); bodies never reach the report."""
import hashlib
import json
import subprocess
from pathlib import Path

import httpx

LINE = "main"  # the flow is read from GET /api/lines: main is bound to whatever the live stack pins
OWNER_GW, OWNER_CS = "gateway synapse-42", "call-live synapse-d1"


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in Path(root).rglob("*") if p.is_file()):
        h.update(f.relative_to(root).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def repo_flows_untouched(repo: Path, before: str, report) -> None:
    """The repo's flows/ is byte-identical to its start and git sees no change in it."""
    status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "flows/"], capture_output=True, text=True).stdout
    same = tree_hash(repo / "flows") == before and status.strip() == ""
    report.add("repo flows/ untouched by the run", "PASS" if same else "FAIL", "" if same else "the repo's flows folder changed")


def login(gw: httpx.Client, origin: str, name: str, password: str) -> dict | None:
    """Signs in and returns the headers a write needs (Origin, Sec-Fetch-Site, X-CSRF-Token); None when the login fails."""
    if gw.post("/api/login", headers={"Origin": origin}, json={"username": name, "password": password}).status_code != 204:
        return None
    me = gw.get("/api/me")
    return {"Origin": origin, "Sec-Fetch-Site": "same-origin", "X-CSRF-Token": me.json()["csrf"]} if me.status_code == 200 else None


def judge(report, step: str, r: httpx.Response, ok, owner: str = OWNER_GW, want: int | tuple = (200,), why: str = "") -> bool | None:
    """404/405 -> NOT YET; the wanted status and ok(body) -> PASS; anything else FAIL with the status. None when the route is absent."""
    if r.status_code in (404, 405):
        report.add(step, "NOT YET", f"owner {owner}")
        return None
    want = (want,) if isinstance(want, int) else want
    try:
        body = r.json()
    except ValueError:
        body = None
    good = r.status_code in want and bool(ok(body))
    report.add(step, "PASS" if good else "FAIL", "" if good else (why + " " if r.status_code in want else "") + f"status {r.status_code}")
    return good


def save(wire, report, name: str, r: httpx.Response) -> None:
    """The response body to the wire dump; a body holding a secret is refused (never written)."""
    if wire is None or not r.is_success:
        return
    try:
        wire.save(name, "", r.json())
    except ValueError:
        report.add(f"wire {name}", "FAIL", "a secret is in the body; not written")


def open_call(cs: httpx.Client, base: str, handoff: Path, hdr: dict) -> dict | None:
    """A call on line main with its worker token (read at once: the next dispatch replaces the handoff) and its staff detail."""
    r = cs.post("/calls", headers={"Origin": base}, json={"line": LINE})
    if r.status_code != 200:
        return None
    cid = r.json()["call_id"]
    meta = json.loads(handoff.read_text() or "{}")
    if meta.get("call_id") != cid:
        return None
    auth = {"Authorization": f"Bearer {meta['worker_token']}"}
    cs.post(f"/calls/{cid}/caller_joined", headers=auth)
    d = cs.get(f"/staff/calls/{cid}", headers=hdr)
    return {"id": cid, "auth": auth, "staff": d.json() if d.status_code == 200 else {}}


def shows(body, flow: str, version: str, step: str | None = None) -> bool:
    body = body or {}
    ref = body.get("graph_ref") or {}
    return (body.get("flow"), body.get("version")) == (flow, version) and ref.get("version") == version and (step is None or body.get("step") == step)


def publish_and_bind(gw: httpx.Client, wh: dict, cs: httpx.Client, cs_base: str, hdr: dict, handoff: Path, flows_dir: Path, report, wire=None) -> None:
    """`gw` is signed in, `wh` its write headers, `hdr` the staff header, `flows_dir` the gateway's flows folder."""
    def post(path, body):
        return gw.post(path, headers=wh, json=body)

    lines_r = gw.get("/api/lines")
    pin = next((e for e in (lines_r.json().get("items", []) if lines_r.status_code == 200 else []) if e.get("id") == LINE), None)
    cur = {"flow": pin["flow"], "version": pin["version"]} if pin else None
    FLOW = cur["flow"] if cur else None
    flows_r = gw.get("/api/flows")
    item = next((i for i in (flows_r.json().get("items", []) if flows_r.status_code == 200 else []) if FLOW and i.get("name") == FLOW), None)
    if lines_r.status_code == 200 and cur is None:
        report.add("publish-and-bind setup (GET /api/lines)", "FAIL", f"no line {LINE} in GET /api/lines, so the flow and pin are unknown")
        return
    if cur is None or item is None or not item.get("versions"):
        report.add("publish-and-bind setup (GET /api/lines, GET /api/flows)", "NOT YET" if 404 in (lines_r.status_code, flows_r.status_code) else "FAIL",
                   f"owner {OWNER_GW}" if 404 in (lines_r.status_code, flows_r.status_code) else f"status {lines_r.status_code}/{flows_r.status_code}")
        return
    latest = max(item["versions"], key=lambda v: v["version"])
    base = {"version": latest["version"], "sha256": latest["sha256"]}
    src = gw.get(f"/api/flows/{FLOW}/versions/{latest['version']}")
    if src.status_code != 200:
        report.add("changed graph built from the latest version", "FAIL", f"status {src.status_code}")
        return
    graph = {**src.json()["graph"], "start": "lost_card"}

    v = post("/api/flows/validate", {"graph": graph})
    judge(report, "canvas validate accepts the changed graph (POST /api/flows/validate)", v,
          lambda b: b["ok"] is True and not any(i.get("severity") == "error" for i in b["issues"]), "validator refused")

    a = open_call(cs, cs_base, handoff, hdr)
    if a is None:
        report.add("call A on line main before the change", "FAIL", "the call could not be played")
        return
    report.add("call A on line main before the change", "PASS", f"{a['staff'].get('graph_ref', {}).get('version')} step {a['staff'].get('step')}")
    old = (a["staff"].get("graph_ref") or {}).get("version")

    r = post(f"/api/flows/{FLOW}/drafts", {"graph": graph, "base": base})
    if not judge(report, "draft saved (POST /api/flows/{name}/drafts)", r, lambda b: b["state"] == "candidate" and b["version"] > base["version"], want=201):
        return
    save(wire, report, "flows-draft", r)
    new, sha = r.json()["version"], r.json()["sha256"]

    r = post(f"/api/flows/{FLOW}/versions/{new}/publish", {"sha256": sha})
    if not judge(report, "publish the draft (POST /api/flows/{name}/versions/{v}/publish)", r, lambda b: b["state"] == "active" and b["gate"]["ok"] is True, why="gate not ok"):
        return
    save(wire, report, "flows-publish", r)

    r = post(f"/api/lines/{LINE}/bind", {"flow": FLOW, "version": new, "expected": cur})
    if not judge(report, "bind line main to the new version (POST /api/lines/{id}/bind)", r, lambda b: (b["flow"], b["version"]) == (FLOW, new)):
        return
    save(wire, report, "lines-bind", r)

    def adopted(step, flow, version, sha256, name=None):
        def pinned(b):
            line = b["lines"][LINE]
            return b["verified"] is True and (line["flow"], line["version"], line["sha256"]) == (flow, version, sha256)
        r = cs.get("/staff/flows/adopted", headers=hdr)
        if judge(report, step, r, pinned, OWNER_CS, why="not verified or a different pin") and name:
            save(wire, report, name, r)
    adopted("call-state adopted the new pin and verified it (GET /staff/flows/adopted)", FLOW, new, sha, "staff-flows-adopted")

    b = open_call(cs, cs_base, handoff, hdr)
    if b is None:
        report.add("call B on line main after the bind", "FAIL", "the call could not be played")
    else:
        report.add("call B on line main after the bind: staff body shows the new version and first step lost_card",
                   "PASS" if shows(b["staff"], FLOW, new, "lost_card") else "FAIL", "" if shows(b["staff"], FLOW, new, "lost_card") else "version or step is not the new one")
        judge(report, "call B on line main: gateway body shows the new version (GET /api/calls/{id})", gw.get(f"/api/calls/{b['id']}"), lambda x: shows(x, FLOW, new, "lost_card"), why="not the new version")
    a_staff = cs.get(f"/staff/calls/{a['id']}", headers=hdr)
    judge(report, "call A still reports the old version, pinned at creation (GET /staff/calls/{id})", a_staff, lambda x: shows(x, FLOW, old), OWNER_CS, why="the live call moved")
    judge(report, "call A still reports the old version on the gateway (GET /api/calls/{id})", gw.get(f"/api/calls/{a['id']}"), lambda x: shows(x, FLOW, old), why="the live call moved")

    stale = post(f"/api/lines/{LINE}/bind", {"flow": FLOW, "version": new, "expected": cur})  # cur is the pin before the bind: stale now
    judge(report, "bind with a stale expected pin is refused (409 stale_binding)", stale, lambda x: x["error"]["code"] == "stale_binding", want=409)

    cand = post(f"/api/flows/{FLOW}/drafts", {"graph": {**graph, "start": "front", "description": graph.get("description", "") + " (candidate)"}, "base": {"version": new, "sha256": sha}})
    if judge(report, "a third version stays a candidate (POST /api/flows/{name}/drafts)", cand, lambda x: x["state"] == "candidate", want=201):
        refused = post(f"/api/lines/{LINE}/bind", {"flow": FLOW, "version": cand.json()["version"], "expected": {"flow": FLOW, "version": new}})
        judge(report, "bind to a candidate version is refused (409 bind_refused)", refused,
              lambda x: x["error"]["code"] == "bind_refused" and any(r.startswith("version_") for r in x["error"]["details"]["reasons"]), want=409)

    back = post(f"/api/lines/{LINE}/bind", {"flow": cur["flow"], "version": cur["version"], "expected": {"flow": FLOW, "version": new}})
    if judge(report, "rebind line main to the original version", back, lambda x: (x["flow"], x["version"]) == (cur["flow"], cur["version"])):
        orig = next((x for x in item["versions"] if x["version"] == cur["version"]), {})
        adopted("call-state shows the original pin again (GET /staff/flows/adopted)", cur["flow"], cur["version"], orig.get("sha256"))

    for c in (a, b):
        if c:
            cs.post(f"/calls/{c['id']}/end", headers=c["auth"])
    ok = (flows_dir / ".lock").is_file()
    report.add("flows/.lock exists in the temp flows copy after the writes", "PASS" if ok else "FAIL")
