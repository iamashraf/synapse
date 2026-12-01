# Flow steps: do it by hand

Use a flow with an AI step, a confirm and an action. The spec seeds the throwaway flow `bd05_steps` by API. Addresses are from [demo.md](../demo.md#addresses).

## Steps

1. Open http://127.0.0.1:8900/ and sign in with the admin login from `secrets/demo-roster.md`. Open Flows. Show the versions of `bd05_steps` and open the newest one.
2. Press the step `help`. On Parameters, expect a Tools checklist with a knowledge search.
3. Press the step `freeze_confirm`. Expect Action `request_freeze`. On Connections, expect `yes` to `freeze`.
4. Press the step `freeze`. Expect Action `freeze_card`.
5. Press `help`, then Connections. Delete the `timeout` edge to `bye`. Add a connection: target `freeze`, event `timeout`.
6. Press `freeze`. Expect the issue "freeze_card changes state and is reachable without a confirmed yes" and Save off.
7. Press Undo twice. Expect "No problems".
8. Press `human`. Expect Queue `general`.
9. Press Publish, then Publish again. Expect the gate checks, with "Every route can be walked" passed.

## Reset

A published version stays. Seed or save a new draft to repeat.
