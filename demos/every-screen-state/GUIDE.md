# Every screen state: do it by hand

These steps tour the Panel states page in the fixture console. It is not in the live console.

## Before you start

- `cd synapse/console/web && npm run dev:shots`, then open http://127.0.0.1:5174/states.

## Steps

1. Expect the page "Panel states" with nine panels. The first five are "Recent calls" in the states Loading, Empty, Error, Disconnected and Permission denied.
2. Loading shows a skeleton. Empty reads "No calls in the last hour" with Check again. Error reads "Could not load recent calls." with Try again and a reference. Disconnected reads "Live updates paused." Permission denied reads "Not available".
3. The sixth panel, "Live data, depends on your role": as Sol Supervisor it shows a table. In the "Fixture user" select choose the agent. Expect "Not available" and "Your role is agent".
4. In "Hidden or disabled", as the agent, expect "Take over is not shown. It needs a supervisor role." and Order replacement disabled with "Needs level 2. Caller is level 1." Switch back to the supervisor. Expect a Take over button.
5. In "Masked value, audited reveal", press Reveal. Expect `4000 0000 0000 1111` and "Written to the audit log". It hides again after 10 seconds.
6. In "Dangerous action and feedback", press Show a toast. Expect "Published." and "Cards line v7 is active."

## Reset

Reload the page. Nothing is stored.
