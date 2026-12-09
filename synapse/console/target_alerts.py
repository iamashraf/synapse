"""Service alerts for missed blocking targets: one alert per (agent, version, measure) while the live version misses it.

call-state names each live agent's blocking targets (/staff/flows/adopted); the Reader scores them as the Performance tab
does; the callstate Tracker holds one alert per miss and resolves it once the miss has stayed away for clear_s. Alerts
join call-state's own on /api/alerts: no other notification channel. Memory only, as the other service alerts.

shortcut: scored at most every TTL seconds over what the Performance tab reads; push on the miss when alerts get a push."""
import asyncio
import json
import logging
import time

from synapse.callstate.limits import env_setting
from synapse.callstate.service_alerts import Tracker

from .callstate_client import CallStateDown
from .errors import ApiError

log = logging.getLogger("synapse.console")
TTL = 60.0


class TargetAlerts:
    def __init__(self, client, measured, clock=time.time):
        self.client, self.measured, self.clock = client, measured, clock
        self.tracker = Tracker(env_setting("ALERT_CLEAR_SECONDS", "60", float, 0))
        self._at, self._lock = float("-inf"), asyncio.Lock()

    async def alerts(self) -> list[dict]:
        async with self._lock:
            now = self.clock()
            if now - self._at < TTL or self.client is None:
                return self.tracker.open()
            self._at = now  # a failed read waits the TTL too
            try:
                found, meta = await self._misses()
            except (CallStateDown, ApiError, KeyError, TypeError, AttributeError) as e:  # unknown is not resolved: keep what is open
                log.warning(json.dumps({"event": "target_alerts_unavailable", "error_type": type(e).__name__}))
                return self.tracker.open()
            return self.tracker.update(found, now, meta)

    async def _misses(self) -> tuple[dict, dict]:
        found, meta = {}, {}
        for agent, live in ((await self.client.adopted()).get("agents") or {}).items():
            for x in (await self.measured(agent, live["targets"]))["versions"]:
                for m in x["measures"] if x["version"] == live["version"] else ():
                    if m["missed"] and m["blocks"]:
                        key = f"target_missed:{agent}:{x['version']}:{m['id']}"
                        found[key], meta[key] = "target_missed", {"agent": agent, "version": x["version"], "measure": m["id"]}
        return found, meta
