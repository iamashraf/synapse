# A quiet caller: do it by hand

You call a line and say nothing. The assistant greets you, waits, then says goodbye and ends the call. You need one browser window and a microphone you keep silent (or muted after the greeting).

## Before you start

- Address: customer page http://help.localhost:8901/ ([demo.md, Addresses](../demo.md#addresses)).
- The owner has bound "Branch hours and fees" to a version with a short start-step timeout (see the README, Owner steps). On a shipped line the wait is 30 minutes.
- No other call may be live.

## Steps

1. Open the customer page. In Call us, pick the line "Branch hours and fees".
2. Press Call us and allow the microphone. Expect "On a call" and the timer.
3. Expect the greeting: "Hello, you're through to Synapse Bank. How can I help today?"
4. Say nothing. You can press Mute. Expect no prompt from the assistant.
5. After the line's timeout, expect: "I haven't heard from you, so I'm going to end the call now. Goodbye."
6. Expect "Call ended" on the page, with the call length and "How was this call?". You can press Skip.

## Reset

Nothing on this page. The owner binds "Branch hours and fees" back to its earlier version.
