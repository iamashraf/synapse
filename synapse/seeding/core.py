"""The runner every construct shares: prerequisites, one printed line per object, and the exit codes."""
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

OK, FAILED, REFUSED, DRIFT = 0, 1, 2, 3
CHANGES = ("create", "update", "remove")  # what an apply does; a dry run exits 3 on any of them
DRIFTS = CHANGES + ("skipped-foreign", "invalid")  # what --check refuses: "extra" and "unchanged" are fine
DONE = {"create": "created", "update": "updated", "remove": "removed"}
PACKS = ("platform", "sample-bank")
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def is_loopback(host: str | None) -> bool:
    """*.localhost is loopback by RFC 6761: the console answers console.localhost on its TLS posture."""
    return host in LOOPBACK or bool(host and host.endswith(".localhost"))


class Refuse(Exception):
    """A prerequisite is missing or the command is wrong: exit 2, the message says what to run first."""


class StepFailed(Exception):
    """One object could not be applied: exit 1 at the end. The message names the step and never a response body."""


@dataclass
class Item:
    label: str  # "<kind>/<name>"
    action: str  # unchanged, create, update, remove, extra, skipped-foreign, invalid
    detail: str = ""
    data: Any = None


@dataclass(frozen=True)
class Construct:
    name: str
    klass: str  # S written through an API or a file, C owner config, K derived, B repo data
    summary: str
    plan: Callable[["Ctx"], list[Item]]
    apply: Callable[["Ctx", Item], None]
    requires: tuple[str, ...] = ()  # constructs whose --check must pass first
    needs_console: bool = False
    after: Callable[["Ctx"], None] | None = None  # runs once when an apply changed something: the restart a service needs


@dataclass
class Ctx:
    root: Path
    env: Mapping[str, str] = field(default_factory=lambda: os.environ)
    packs: tuple[str, ...] = PACKS
    force: bool = False
    reset: bool = False  # callers only: replace the base callers
    http: httpx.Client | None = None  # tests pass a client on an in-process console
    out: Callable[[str], None] = print
    sleep: Callable[[float], None] = time.sleep
    _console: Any = None
    _http: Any = None

    @property
    def console_url(self) -> str:
        return self.env.get("SEED_CONSOLE_URL", "http://127.0.0.1:8900").rstrip("/")

    def pack_dir(self, name: str) -> Path | None:
        return self.root / "seed" / name if name in self.packs else None

    def console(self):
        from .client import ConsoleClient
        if self._console is None:
            self._console = ConsoleClient.from_ctx(self)
        return self._console

    def http_client(self) -> httpx.Client:
        """The console connection, before any sign-in: `staff` needs it to wait for the console while it holds no credentials yet."""
        from .client import open_http
        if self._http is None:
            self._http = open_http(self)
        return self._http

    def wait_console(self) -> None:
        secs = float(self.env.get("SEED_WAIT_SECS", "60"))
        end = time.monotonic() + secs
        client = self.http_client()
        while True:
            try:
                if client.get(self.console_url + "/api/health").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if time.monotonic() >= end:
                raise Refuse(f"the console at {self.console_url} is not ready after {secs:.0f} s: start the stack first")
            self.sleep(1.0)


def run(c: Construct, ctx: Ctx, registry: Mapping[str, Construct], *, dry_run=False, check=False, quiet=False) -> int:
    say = (lambda _: None) if quiet else ctx.out
    for need in c.requires:
        if run(registry[need], ctx, registry, check=True, quiet=True) != OK:
            raise Refuse(f"{need} is not in place; run first: scripts/seed {need}")
    if c.needs_console:
        ctx.console()  # credentials first: a missing file is cheaper to report than a missing service
        ctx.wait_console()
    try:
        items = c.plan(ctx)
    except StepFailed as e:
        say(f"{c.name}: failed: {e}")
        return FAILED
    if dry_run or check:
        for it in items:
            say(f"{c.name}/{it.label}: {it.action}" + (f" ({it.detail})" if it.detail else ""))
        bad = DRIFTS if check else CHANGES
        return DRIFT if any(i.action in bad for i in items) else OK
    failed = changed = 0
    for it in items:
        if it.action in CHANGES:
            try:
                c.apply(ctx, it)
                changed += 1
                say(f"{c.name}/{it.label}: {DONE[it.action]}")
            except StepFailed as e:
                failed += 1
                say(f"{c.name}/{it.label}: failed: {e}")
        else:
            failed += it.action == "invalid"
            say(f"{c.name}/{it.label}: {it.action}" + (f" ({it.detail})" if it.detail else ""))
    if changed and c.after:
        c.after(ctx)
    return FAILED if failed else OK
