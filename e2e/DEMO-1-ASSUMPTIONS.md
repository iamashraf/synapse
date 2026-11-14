# Demo 1 spec: what it relies on

Paths are in the console web app (W = `synapse/console/web/src`) and the console gateway (C = `synapse/console`).
CONTRACT = `slice-api-contract.md` v1.3 (the SDD track folder). Nothing here was run; no stack was started.

**Blocker for the gateway owner: no code in this tree serves `GET /api/calls`, `GET /api/calls/{id}` or `GET /api/events`.** C/routes_table.py lists none of them, `create_app` gets no router for them in `run_serve` (C/__main__.py:37), and C/app.py:143 answers any unknown `/api/*` with 404. The spec cannot pass until they exist.

| Relied on | Confirmed at | Status |
|---|---|---|
| `POST /api/login` 204 + cookie `session` (HTTP) | C/auth.py:56,166,175 | confirmed |
| Host `127.0.0.1:8900` allowed on HTTP | C/app.py:78,121 | confirmed |
| Login labels `Username`, `Password`, button `Sign in` | W/features/login/messages.ts:5,8,10 | confirmed (changed from regex guesses) |
| Dev banner "plain http / loopback" | none in W | removed; the page has no such banner |
| `/wall` route, h1 `Live wall`, needs `calls.watch` (admin has it) | W/app/routes.ts:32, features/wall/messages.ts:3 | confirmed |
| Wall row has `<a href>` | not true: row opens on double-click / Enter | changed: `getByRole('row')` + dblclick |
| Row holds the call id text (`data-call-id`) | W/features/wall/WallScreen.tsx:53,175 | confirmed |
| Detail route `/wall/{id}` | W/app/routes.ts:33 | confirmed |
| Path list `aria-label="Path taken"`, transcript `role=log` `aria-label="Call transcript"`, turn label `Caller` | W/features/wall/CallDetailScreen.tsx:196,125; wall/messages.ts detailMessages | confirmed |
| Ended banner title `Call ended` | CallDetailScreen.tsx:231, messages `ended` | confirmed |
| Ended reason shown on the page | not parsed or shown (W/api/schemas.ts:76-83) | removed; reason read from API and SSE only |
| Call item fields `id,line,state,step,trace_id` | W/api/schemas.ts:53-70; CONTRACT line 28 | UNCONFIRMED server side |
| Detail `path[{step,event,at}]`, `transcript[{who,text,at}]`, `state`, `ended_reason` | schemas.ts:76-83; CONTRACT v1.3 (`ended_reason` is not parsed by the page) | UNCONFIRMED server side |
| SSE `call.started/step/transcript/ended` with `id` in data; `ended` has `reason` | W/live/events.ts:11-33 (page parses `ended` as `{id,at}` only); CONTRACT v1.3 | UNCONFIRMED server side |
| SSE route `/api/events`, cookie auth | W/live/LiveProvider.tsx:68 | UNCONFIRMED server side |
| Caller helpers `openCall()` -> `{page,call.call_id,context}`, `say(page,wav)`, `synth(text)`, `hangUp(page)` | e2e/lib/caller.mjs:45,83,182; flow.mjs:226 | confirmed |
| Container `synapse-console-1` | compose project `synapse` (deploy/compose.yaml:6), service `console` (:186), same pattern as `synapse-callstate-1` in e2e/lib/stack.mjs:53 | confirmed by pattern, not by `podman ps` |
| `users add NAME --role admin` prompts `Password:` then `Password again:` on a tty; `users disable NAME` | C/__main__.py:54-83 | confirmed |
| Password rule 12+ chars, 8+ distinct, not containing the name | C/users.py:44-50 | confirmed |

## Changes to the draft
- add-user.py never answered the second prompt (its counter was not reset with the buffer) and would have hung 60 s: fixed, and it now kills the child on timeout.
- The API helper throws `GET <path> answered <status>` on a non-200 so a missing route reads clearly; no body is printed.
- The spec skips the page's own event stream when collecting bodies, and also scans the visible page text for the PIN, card number and tokens.
- Cleanup `users disable` can no longer hide the test's own failure.
- Timeouts: 60 s polls (0.5 s interval), 30 s page waits, 90 s add-user, 30 s disable, 8 min test. No fixed sleeps.

## Wanted from the console owner (synapse-45)
- `data-testid` on: sign-in form fields and button, the wall table row (`wall-row-{id}`), the call-detail step fact, the path list, the transcript turns (`turn-caller`, `turn-agent`), the ended banner, and a displayed ended reason (`call-ended-reason`).
- A visible "plain HTTP on loopback" notice when the cookie is not Secure (the plan names one; the page has none).

## Questions for the gateway owner (synapse-42)
- Where are `/api/calls`, `/api/calls/{id}` and `/api/events` served?
- Does `call.ended` carry `reason` and does the detail carry `ended_reason`, as CONTRACT v1.3 says?
- Is `call.started` data the flat list item with `id`?
