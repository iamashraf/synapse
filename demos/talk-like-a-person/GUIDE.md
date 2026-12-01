# Talk like a person: do it by hand

You call the Main line and speak like a person, then read the call as the supervisor. You need two browser windows and a microphone.

## Before you start

- Addresses: customer page http://help.localhost:8901/, console http://127.0.0.1:8900/ ([demo.md, Addresses](../demo.md#addresses)). The supervisor login is in `secrets/demo-roster.md`.
- No other call is live. You stay unverified: say no real personal data.

## Steps

1. Customer window: pick the line "Main line" and press Call us. Expect "On a call" and the greeting.
2. Say "Hi, I would like to ask about", stop for half a second, then say "your branch opening hours." Expect one answer after the whole question.
3. Ask "Please explain in detail how your personal loans work." About 2 seconds into the answer say "Sorry, stop there. I have another question." Expect the assistant to stop and listen.
4. Say "What are your weekend hours, and what is the current loan rate?" Expect both answered.
5. Say "Actually, I have lost my debit card." Expect the assistant to follow.
6. Press End call. Expect "Call ended".
7. Console window: sign in as the supervisor and open the call from `/wall` (filter Ended). Expect "… interrupted" under the cut-off answer, and your paused sentence as one caller turn.

## Reset

None: only a call record is kept.
