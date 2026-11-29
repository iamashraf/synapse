# My calls: do it by hand

An agent reads the calls and chats they handled. Read only. You need one console window.

## Before you start

- Login: `demo-agent-1` from `secrets/demo-roster.md`. It must have handled at least one call or chat.
- Address: console http://127.0.0.1:8900/ ([demo.md, Addresses](../demo.md#addresses)).

## Steps

1. Sign in as `demo-agent-1` and open Desk. Expect "Agent desk" and "You are offline".
2. In the menu, press My calls. Expect the heading "My calls" and "Calls and chats you handled, newest first. Only your own. Read only."
3. Read the table "Calls you handled": When, How it ended, Call, Channel, Line, Length, Summary.
4. Expect the Call column to show "…" and four characters, never a whole ID.
5. Click a row. Nothing opens.
6. Optional: sign in as `demo-agent-2` in a private window and open My calls. Expect other rows, none of agent one's.

## Reset

None: the page changes nothing.
