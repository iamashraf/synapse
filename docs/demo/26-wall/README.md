# Demo 26: wall

A supervisor watches the live wall. A caller starts a chat on the help page and a new row appears. The supervisor filters Live, Ended and All, then the caller ends the chat and the row turns Ended.

Role: supervisor (demo-sup-1) and a caller chat. About 1 to 2 minutes of narration. The spec is `e2e/demo/26-wall.spec.mjs` and the lines are in `narration.json`.

## Needs

- The live stack up, with the caller page on :8901.
- Nobody else on the stack: the new row is found by comparing the live list before and after.

## Leaves behind

- One ended chat on the call list (one or two model calls spent), and an audit row for the detail page the demo opens.

The spec backs up `flows/` and writes `writes.json` into `$DEMO_OUT/26-wall/` before any write. It writes no flow.

## Differences from the plan

- A chat stands in for a background call. The wall lists chats and calls alike.
- The wall asks the server for live calls only. A call that ended before the page opened is not listed, so the demo ends its own chat while the wall is open.
- The "N new" chip shows only when the page is scrolled down. It is not part of this demo.

## Run

```sh
scripts/demo_narration.sh 26-wall
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/26-wall.spec.mjs
```

The spec refuses without `DEMO_CONFIRM=1` and prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

## Record

```sh
node scripts/demo_narrated_mux.mjs $DEMO_OUT/26-wall $DEMO_OUT/26-wall/supervisor.webm docs/demo/26-wall/26-wall-demo.mp4
```

Check the size (at most 2 MB), then check frames at 1 fps before you commit the MP4.
