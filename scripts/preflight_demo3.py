"""Demo-3 preflight, online half: against a RUNNING stack, does each demo scenario have what it needs? Read-only (GETs and logins only);
it starts, resets and changes nothing, and calls no model.

Run: .venv/bin/python scripts/preflight_demo3.py [--strict]     (self-test with no stack: --selftest)
Prints PASS / NOT YET / FAIL per check; exits 1 only on a FAIL (--strict: on a NOT YET too). NOT YET = the flag, service or branch is not on.
Env (all optional): PREFLIGHT_CONSOLE (http://127.0.0.1:8900), PREFLIGHT_ROSTER (secrets/demo-roster.md), PREFLIGHT_KNOWLEDGE_URL,
PREFLIGHT_CALL_ID + PREFLIGHT_CALL_TOKEN (a live call, for the grounded-answer check), PREFLIGHT_STUDIO_URL, PREFLIGHT_CALLER_URL,
PREFLIGHT_LANGFUSE_URL (http://127.0.0.1:3000), PREFLIGHT_KNOWLEDGE_EXEC (a prefix that runs a command in the knowledge container,
e.g. "podman compose -f deploy/compose.yaml exec -T knowledge"; used when there is no URL, the service publishes no host port). Passwords and tokens are never printed: notes carry status codes and counts only."""
import os
import re
import subprocess
import sys
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))  # run as a script
from scripts.preflight import Report  # noqa: E402
from scripts import preflight_demo2 as demo2  # noqa: E402
from synapse import specialists  # noqa: E402
from synapse.flow import store  # noqa: E402
from synapse.workers.flow_engine import ENGINES  # noqa: E402

# who -> roster name; probe path -> expected status per who (the console's route table, synapse/console/routes_table.py)
USERS = {"admin": "demo-admin-1", "supervisor": "demo-sup-1", "agent": "demo-agent-1"}
PROBES = {
    "/api/routing/mode": {"admin": 200, "supervisor": 200, "agent": 403},
    "/api/alerts": {"admin": 403, "supervisor": 200, "agent": 403},
    "/api/tools": {"admin": 200, "supervisor": 403, "agent": 403},
}
MONITOR = ("/api/team/presence", "/api/queue/overview", "/api/alerts")
QUESTION = "What is the daily ATM withdrawal limit?"  # shortcut: one seeded question; tune to the corpus if the demo docs change


def roster(path: Path) -> dict[str, str]:
    """name -> password from the roster table (same shape as synapse.console.seed)."""
    out = {}
    for line in path.read_text().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == 6 and cells[0] != "name" and not set(cells[0]) <= set("-: "):
            out[cells[0]] = cells[4]
    return out


def call(client: httpx.Client, method: str, url: str, **kw):
    """(status, json or None); (None, error class name) when unreachable. Never raises, never echoes a body."""
    try:
        r = client.request(method, url, timeout=5, **kw)
    except httpx.HTTPError as e:
        return None, type(e).__name__
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, None


def login(base: str, name: str, password: str) -> httpx.Client | None:
    c = httpx.Client()
    status, _ = call(c, "POST", f"{base}/api/login", json={"username": name, "password": password},
                    headers={"origin": base})  # the console's CSRF check 403s a login with no matching Origin
    return c if status == 204 else None  # the console answers 204, no body (synapse/console/auth.py)


def check(env: dict, report: Report) -> None:
    con = env["console"].rstrip("/")
    st, _ = call(httpx.Client(), "GET", f"{con}/api/health")
    report.add("console healthy", "PASS" if st == 200 else "FAIL", f"status {st}")
    if st != 200:
        return  # nothing below can be answered without the console
    roster_path = Path(env["roster"])
    pw = roster(roster_path) if roster_path.is_file() else {}
    missing = [n for n in USERS.values() if n not in pw]
    report.add("seed roster has admin, supervisor and agent", "FAIL" if missing else "PASS",
               f"missing {', '.join(missing)}; run STACK_DEMO=1 scripts/stack.sh seed" if missing else "")
    if missing:
        return
    clients = {}
    for role, name in USERS.items():
        clients[role] = login(con, name, pw[name])
        report.add(f"sign in as {role}", "PASS" if clients[role] else "FAIL")
    for path, want in PROBES.items():
        for role, expect in want.items():
            if clients[role] is None:
                continue
            got, _ = call(clients[role], "GET", f"{con}{path}")
            report.add(f"RBAC {role} GET {path} -> {expect}", "PASS" if got == expect else "FAIL", f"got {got}")
    sup = clients["supervisor"]
    if sup:
        st, body = call(sup, "GET", f"{con}/api/routing/mode")
        mode = body.get("mode") if isinstance(body, dict) else None
        report.add("routing_mode readable", "PASS" if st == 200 and mode in (0, 1, 2) else "FAIL", f"status {st}, mode {mode}")
        for path in MONITOR:
            got, _ = call(sup, "GET", f"{con}{path}")
            report.add(f"supervisor monitor {path}", "PASS" if got == 200 else "FAIL", f"status {got}")
    if clients["admin"]:
        st, body = call(clients["admin"], "GET", f"{con}/api/tools")
        items = body.get("items", []) if isinstance(body, dict) else []
        ext = [i for i in items if i.get("connector")]
        live = [i for i in ext if i.get("state") == "active"]
        report.add("registered connector tool active", "PASS" if live else "FAIL" if st != 200 else "NOT YET",
                   f"status {st}, {len(live)} active of {len(ext)} connector tools (tools-registry-r2 / tools-runtime-r2)")
    knowledge(env, report)
    optional(report, "studio service reachable (profile)", env.get("studio"), "/healthz", "STUDIO_URL not given; studio is a compose profile")
    optional(report, "caller page host", env.get("caller"), "/", "caller-page-r not merged, no customer compose service")
    lf = env["langfuse"].rstrip("/")
    st, _ = call(httpx.Client(), "GET", f"{lf}/api/public/health")
    report.add("Langfuse reachable", "PASS" if st == 200 else "FAIL", f"status {st}")
    # shortcut: the viewer account comes from LANGFUSE_INIT_* and its password is not on the roster, so it is not probed
    report.add("Langfuse viewer seeded", "NOT YET", "no viewer credentials on the roster; check by hand")


def optional(report: Report, name: str, base: str | None, path: str, why: str) -> None:
    if not base:
        report.add(name, "NOT YET", why)
        return
    st, _ = call(httpx.Client(), "GET", base.rstrip("/") + path)
    report.add(name, "PASS" if st and st < 400 else "FAIL", f"status {st}")


HEALTHZ = "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8802/healthz', timeout=3).read().decode())"


def exec_healthz(prefix: str, run=subprocess.run):
    """(status, json or None) of the knowledge /healthz read from inside its container; a read-only `exec`, nothing started or changed."""
    import json
    try:
        r = run([*prefix.split(), "python", "-c", HEALTHZ], capture_output=True, text=True, timeout=20)
        return (200, json.loads(r.stdout)) if r.returncode == 0 else (None, f"exit {r.returncode}")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return None, type(e).__name__


def knowledge(env: dict, report: Report) -> None:
    base = env.get("knowledge")
    if not base and env.get("knowledge_exec"):
        st, body = exec_healthz(env["knowledge_exec"], env.get("exec_runner", subprocess.run))
        n = body.get("passages") if isinstance(body, dict) else None
        report.add("knowledge corpus loaded (via exec)", "PASS" if st == 200 and isinstance(n, int) and n > 0 else "FAIL", f"status {st}, passages {n}")
        report.add("grounded answer path", "NOT YET", "needs the knowledge URL and a live call (search is token-gated)")
        return
    if not base:
        report.add("knowledge corpus loaded", "NOT YET", "PREFLIGHT_KNOWLEDGE_URL not given (the service publishes no host port)")
        report.add("grounded answer path", "NOT YET", "needs the knowledge URL and a live call")
        return
    st, body = call(httpx.Client(), "GET", base.rstrip("/") + "/healthz")
    n = body.get("passages") if isinstance(body, dict) else None
    report.add("knowledge corpus loaded", "PASS" if st == 200 and isinstance(n, int) and n > 0 else "FAIL", f"status {st}, passages {n}")
    cid, tok = env.get("call_id"), env.get("call_token")
    if not (cid and tok):
        report.add("grounded answer path", "NOT YET", "PREFLIGHT_CALL_ID/PREFLIGHT_CALL_TOKEN not given")
        return
    st, body = call(httpx.Client(), "POST", base.rstrip("/") + "/search", headers={"Authorization": f"Bearer {tok}"},
                    json={"call_id": cid, "query": QUESTION, "tier": "unverified"})
    cited = isinstance(body, dict) and body.get("status") == "ok" and any(p.get("document") for p in body.get("passages", []))
    report.add("grounded answer path (search returns a cited passage)", "PASS" if st == 200 and cited else "FAIL", f"status {st}")


def compose_env(files, key: str) -> list[str]:
    """Every value the compose files give `key` (line scan: no YAML parser in the project env)."""
    out = []
    for f in files:
        p = Path(f)
        out += re.findall(rf'^\s*{key}:\s*"?([\w.-]+)"?', p.read_text(), re.M) if p.is_file() else []
    return out


# shortcut: offline reads of the repo (flows, tier table, compose env); what a RUNNING container really got is only known live
def scenarios(env: dict, report: Report) -> None:
    """DEMO-PATH scenarios 1 (built-in tools), 2 (handoff), 7b (verify by voice) and 11 (LangGraph engine). No stack needed."""
    root = Path(env.get("flows_root", store.FLOWS_ROOT))
    for case in demo2.CASES[:3]:  # main/lost-card, account, product: the tools each case must grant (scenario 1)
        before = len(report.rows)
        demo2.check_case(case, report, root)
        report.rows[before:] = [(f"scenario 1 {n}", v, d) for n, v, d in report.rows[before:]]
    before = len(report.rows)
    demo2.check_case(demo2.CASES[3], report, root)  # person_line: NOT YET until 1a's flow lands
    report.rows[before:] = [(f"scenario 2 {n}", v, d) for n, v, d in report.rows[before:]]
    report.add("scenario 2 specialists defined", "PASS" if len(specialists.names()) > 1 else "FAIL", f"{len(specialists.names())} specialists")
    files = env.get("compose", [])
    human = "1" in compose_env(files, "ESCALATION_HUMANS")
    report.add("scenario 2 ESCALATION_HUMANS on in the demo compose", "PASS" if human else "NOT YET", "off in the default stack; compose.demo.yaml sets it")
    may = any(allowed for _, allowed in specialists.MIN_TIER.values())
    report.add("scenario 7b tier table lets a voice match count", "PASS" if may else "FAIL", "")
    on = "1" in compose_env(files, "SYNAPSE_VOICE_AS_STRONG")
    report.add("scenario 7b SYNAPSE_VOICE_AS_STRONG on in the demo compose", "PASS" if on else "NOT YET", "branch voice-optin + voice-optin-b3 for the enrolled voice")
    report.add("scenario 7b enrolled voice to verify against", "NOT YET", "needs voice-optin + voice-optin-b3 (or VOICEPRINT_SEED) on a live stack")
    engines = compose_env(files, "FLOW_ENGINE")
    bad = [e for e in engines if e not in ENGINES]
    report.add("scenario 11 FLOW_ENGINE valid", "FAIL" if bad else "PASS" if "langgraph" in engines else "NOT YET",
               f"not one of {', '.join(ENGINES)}" if bad else "unset means direct; branch langgraph-w3-r sets it")


def run(env: dict, strict: bool = False) -> int:
    report = Report()
    check(env, report)
    scenarios(env, report)
    print(report.summary())
    n = {v: sum(r[1] == v for r in report.rows) for v in ("PASS", "NOT YET", "FAIL")}
    print(f"{n['PASS']} PASS, {n['NOT YET']} NOT YET, {n['FAIL']} FAIL")
    return report.exit_code() or int(strict and n["NOT YET"] > 0)


def env_from(e=os.environ) -> dict:
    return {"console": e.get("PREFLIGHT_CONSOLE", "http://127.0.0.1:8900"), "roster": e.get("PREFLIGHT_ROSTER", str(REPO / "secrets/demo-roster.md")),
            "knowledge": e.get("PREFLIGHT_KNOWLEDGE_URL"), "call_id": e.get("PREFLIGHT_CALL_ID"), "call_token": e.get("PREFLIGHT_CALL_TOKEN"),
            "studio": e.get("PREFLIGHT_STUDIO_URL"), "caller": e.get("PREFLIGHT_CALLER_URL"),
            "langfuse": e.get("PREFLIGHT_LANGFUSE_URL", "http://127.0.0.1:3000"), "knowledge_exec": e.get("PREFLIGHT_KNOWLEDGE_EXEC"),
            "compose": [str(REPO / "deploy/compose.yaml"), str(REPO / "deploy/compose.demo.yaml")]}


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if set(argv) - {"--selftest", "--strict"}:  # fail closed: a typo must never start a run
        print("usage: preflight_demo3.py [--selftest | --strict]", file=sys.stderr)
        return 2
    if "--selftest" in argv:  # offline: the same checks against the fake stack in tests/fake_stack.py, nothing leaves loopback
        from tests.fake_stack import serve
        with serve() as env:
            env['compose'] = env_from()['compose']
            return run(env)
    return run(env_from(), strict="--strict" in argv)


if __name__ == "__main__":
    sys.exit(main())
