# Chat room end signal

`CHAT_ROOM_TIMEOUT_S = 86400` (`synapse/callstate/app.py:173`) keeps a chat's LiveKit room open for 24 h. This note shows that call-state already ends chats on real signals, so the 24 h value is only a leak bound. It proposes a short backstop, a 2 h chat cap and a room reconciler instead of any new signal.

## Why LiveKit events cannot end a chat

A pure chat caller never joins the room: the page talks to call-state over SSE. The agent is not counted as a participant (`app.py:172`), so `participant_disconnected` and "room empty" never fire for a chat. For chat+voice, the watcher already handles the voice leg (`synapse/callstate/watcher.py:133-140`).

## Signals that exist today

| Signal | Where | Effect |
|---|---|---|
| Page left: last SSE stream closes | `chat_routes.py:171-183` sets `chat_left`, a reconnect clears it (`:201`) | `reap()` ends the call after `CHAT_GONE = 120` s (`app.py:182`, `:2135-2141`) |
| Idle: no accepted line | `CHAT_IDLE = 600` s from `chat_ok` (`app.py:171`, `:2131-2134`), restored from `last_message_at` on restart (`:1259`) | call ends `idle` |
| End propagates | `finish()` deletes the room on a thread (`app.py:3802-3806`); the worker's poll gets 409 (`workers/chat_inbound.py:41-45`) and shuts the job (`workers/agent.py:782-785`) | room and job gone |
| Worker dead | watcher redispatches, then hands to a person (`watcher.py:147-170`) | call stays served |

A worker idle report would repeat `CHAT_IDLE`: call-state sees every inbound line already. Do not add one.

## What the 86400 actually guards

It only matters when the end does not reach LiveKit: call-state is down, or `_best_effort` gives up after 3 tries (`app.py:290`). Then the room, and the agent job in it, live for 24 h. The comment at `app.py:170` also promises "2 h from the first message", but nothing enforces it.

## Recommendation

1. Enforce the 2 h cap: `reap()` ends a chat whose `created_at` is older than `CHAT_MAX_S` (reason `max_age`).
2. Set the room backstop to `CHAT_MAX_S + 3600` = 10800 s, used for both `empty_timeout` and `departure_timeout`. `empty_timeout` runs from creation for a chat, so it must exceed the longest legal chat.
3. Add a reconciler to the watcher, once a minute: list `call-*` rooms and delete any whose call is ended or unknown and whose room is older than 60 s. This fixes a failed delete without a wall clock.

## Failure modes

- Client crash or tab close: stream closes, call ends after 120 s.
- Network blip or reload: the page reconnects inside 120 s and `chat_left` clears.
- call-state restart: `chat_left` is memory only, so a page that never comes back is caught by `CHAT_IDLE` within 10 min.
- Worker dead: the watcher redispatches; the call does not end.
- call-state down for long: the worker polls and holds its slot; the 3 h room backstop kicks the agent.
- Room delete fails: the reconciler deletes it within a minute of call-state being healthy.

## Config knobs

Read with `env_setting` like `CALL_TOKEN_TTL` (`app.py:1069`), with bounds:

| Env | Default | Bounds |
|---|---|---|
| `CHAT_IDLE_S` | 600 | 60 to 3600 |
| `CHAT_GONE_S` | 120 | 15 to 600 |
| `CHAT_MAX_S` | 7200 | 600 to 86400 |

The room backstop is derived (`CHAT_MAX_S + 3600`), not a knob.

## Test plan

- Update the two `86400` asserts in `tests/test_callstate_chat_room.py` (`:52`, `:93`) to the derived backstop.
- `reap()` ends a chat past `CHAT_MAX_S` with a fake clock, and leaves a younger one.
- Reconciler: deletes an ended call's room, keeps a live call's room and a room under 60 s old.
- Restart with no reconnect: the call ends by `CHAT_IDLE`.
- Keep the `CHAT_GONE` tests in `tests/test_callstate_chat_stream.py` green.
