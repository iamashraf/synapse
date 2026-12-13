# Console event feeds (SSE)

Two console screens follow a server-sent event feed instead of polling: the builder chat and the gate report. A feed sends ids and state only. The screen reads the content again through its normal route, which checks the role and masks the text.

| Screen | Console route | Studio route | Events |
|---|---|---|---|
| Builder chat | `GET /api/studio/chat/sessions/{s}/events` | `.../assistant/sessions/{sid}/events` | `message` (id and role), `state` (status, pending), `end`, `revoked`, `bye` |
| Gate report | `GET /api/studio/blocks/{kind}/{name}/versions/{v}/gate/events` | `.../blocks/{kind}/{name}/versions/{v}/gate/events` | `gate.started`, `gate.progress`, `gate.settled` (version and status) |

Code: `synapse/studio/api/feeds.py`, the relay `feed_relay` in `synapse/console/studio_api.py`, the web hook `useFeed` in `synapse/console/web/src/live/feed.ts`.

## Rules

- A feed needs the screen's permission (`studio.chat`, `studio.read`). The console rechecks session and role every 5 seconds and ends the stream if either fails.
- The console writes one audit row when a feed opens. Events are not audited.
- The console drops the stream on any studio frame that is not a known event name with flat ids, numbers or flags.
- Caps: 6 feeds per console session, 64 per console process, 8 per user, 64 per studio process. Over a cap the open is 429.
- The studio ends a feed after 300 s with `bye`. The console ends it at 330 s. The client reconnects with `Last-Event-ID` (or `?last_event_id=`).
- Chat events resume from the last message id. A gate feed starts with the current state, so it has no ids.
- The studio pings every 15 s. The console drops the stream after 60 s of silence. Connect timeout is 2 s.

## Fallback

The screens keep their 3 s poll. It pauses only while a feed is open and has sent an event. If the feed fails, the hook retries with back-off (1, 2, 4, 8, 16, then 30 s) and the poll resumes at once. After 8 failures in a row the hook stops and the screen polls as before.
