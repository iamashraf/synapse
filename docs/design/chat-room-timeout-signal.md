# Chat room end signal

`CHAT_ROOM_TIMEOUT_S = 86400` (`synapse/callstate/app.py:173`) keeps a chat's LiveKit room open for 24 h. call-state already ends chats on real signals, so this value only bounds a leak. This note checks what LiveKit can and cannot signal, then proposes a 2 h chat cap, a 3 h backstop and a second delete path from the worker.

## What LiveKit does with a chat room

Sources: the built server is `~/github_space/livekit-quic` @ `7026763` (`deploy/manifest.toml:140`), and `livekit-agents` 1.8.11 in `.venv`.

- An agent never makes a room "occupied". `CloseIfEmpty` skips only rooms with a non-dependent participant, and an `AGENT` kind is dependent (`pkg/rtc/room.go:782-787`, `pkg/rtc/participant.go:618-626`).
- `empty_timeout` counts from room creation until a non-agent first joins (`room.go:470-471`, `:797-800`). `departure_timeout` counts from the last leave, and only after such a join (`room.go:792-796`, `:1436`). Docs: "seconds to keep the room open if no one joins" (300 s default) and "after the last participant leaves" (20 s default), https://docs.livekit.io/reference/other/roomservice-api.md. The server checks every second (`pkg/service/server.go:489`, `room.go:1434`).
- A pure chat caller is on SSE, never in the room. So `participant_disconnected` never fires, and only `empty_timeout` applies, as a wall clock from creation. The comment at `app.py:172` is correct.
- When the room closes, the agent's room disconnects and its job shuts down (`livekit/agents/ipc/job_proc_lazy_main.py:301-306`).
- `close_on_disconnect` closes a session only for a linked participant leaving with CLIENT_INITIATED, ROOM_DELETED or USER_REJECTED (`livekit/agents/voice/room_io/room_io.py:457-485`). Synapse turns it on for voice only (`synapse/workers/agent.py:142`).

LiveKit has no signal for a chat page leaving. That signal has to come from call-state.

## Signals call-state has today

| Signal | Where | Effect |
|---|---|---|
| Page left: last SSE stream closes | `callstate/chat_routes.py:171-183`; a reconnect clears it (`:201`) | `reap()` ends the call after `CHAT_GONE = 120` s (`app.py:182`, `:2135-2141`) |
| Idle: no accepted line | `CHAT_IDLE = 600` s (`app.py:171`, `:2131-2134`), restored on restart (`:1259`) | call ends `idle` |
| End propagates | `finish()` deletes the room, 3 tries (`app.py:3802-3806`, `:290`); the worker's poll gets 409 (`workers/chat_inbound.py:41-45`) and the job shuts down (`workers/agent.py:782-785`) | room and job gone |

A worker idle report would only repeat `CHAT_IDLE`, so do not add one. The comment at `app.py:170` promises "2 h from the first message", but no code enforces it.

## Recommendation

1. Enforce the cap: `reap()` ends a chat older than `CHAT_MAX_S = 7200` from `created_at` (reason `max_age`).
2. Set the chat room's `empty_timeout` and `departure_timeout` to `CHAT_MAX_S + 3600` = 10800 s. `empty_timeout` runs from creation, so it must outlast the longest legal chat.
3. In the worker's `call_over`, call `ctx.delete_room()` (SDK `livekit/agents/job.py:777-792`) before `ctx.shutdown`. If call-state's delete fails, the room still closes as soon as the worker sees the end.

## Failure modes

- Tab close or crash: the stream closes and the call ends after 120 s.
- Network blip or reload: the page reconnects within 120 s.
- call-state restart: `chat_left` is lost, and `CHAT_IDLE` ends the call within 10 min.
- Worker dead: the watcher redispatches (`callstate/watcher.py:147-170`).
- call-state down: the worker keeps polling, and the 3 h `empty_timeout` closes the room and the job.
- Both deletes fail: the 3 h backstop closes the room.

## Config knobs

Read `CHAT_IDLE_S` (600, 60 to 3600), `CHAT_GONE_S` (120, 15 to 600) and `CHAT_MAX_S` (7200, 600 to 86400) with `env_setting`, as `app.py:1069` does. The backstop is derived from `CHAT_MAX_S`, not set on its own.

## Test plan

- Update the `86400` asserts in `tests/test_callstate_chat_room.py:52`, `:93`.
- `reap()` ends a chat past `CHAT_MAX_S` with a fake clock and keeps a younger one.
- Worker `call_over` calls `delete_room` once, then shuts down, and a delete error never blocks shutdown.
- A restart with no reconnect ends the call through `CHAT_IDLE`. Keep `tests/test_callstate_chat_stream.py` green.
