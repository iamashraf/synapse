# Chat becomes a call: do it by hand

You switch a chat to a call, prove who you are, get a person on the desk and listen in as a supervisor. You need three browser windows (use a private window for each console user) and a microphone.

## Before you start

- Logins: the agent and supervisor roles from `secrets/demo-roster.md`. The customer is Ana Demo; her values are in `.secrets/demo/seed-callers.env`.
- Addresses: customer page http://help.localhost:8901/, console http://127.0.0.1:8900/ ([demo.md, Addresses](../demo.md#addresses)).
- No agent may be Ready, and no other call may be live.
- Your own voice will not match Ana Demo's voiceprint (it was enrolled from a synthetic voice). Expect the keypad instead of the voice match in step 7.

## Steps

1. Console window 1: sign in as the agent. Open `/desk`. Expect "Agent desk" with your status Offline.
2. Console window 2: sign in as the supervisor. Open `/wall`. Expect the Live wall.
3. Customer window: open the customer page. Expect the status "Not yet verified".
4. Pick the line "Balance and recent activity". In Chat with us, type "What is my balance, please?" and press Enter. Expect a private Customer ID field under the chat.
5. Press Call instead at the top of the chat, and allow the microphone. Expect "On a call" and "Your chat is kept. You will not need to repeat yourself." The private field is gone.
6. Wait for the assistant to ask for your Customer ID. Say Ana Demo's ID, one character at a time.
7. With the enrolled voice, expect "We have confirmed it is you", the status "Partly verified" and next to it "Your voice matches.". The assistant then moves you to "the team for cards, balances and recent transactions" and may give the balance (zero for Ana Demo). With your own voice, expect "That didn't match" up to three times, then the PIN keypad: type the Customer ID, the card's last 4 digits and the PIN, press Send PIN. Expect "We have confirmed it is you".
8. Desk window: press Ready. Expect "No one is waiting for you".
9. Customer window: say "I would like to talk to a person, please." Expect the assistant to say it is getting a person.
10. Desk window: expect a Voice call offer. Its Summary reads "The caller asked for a person." The badge reads "verified: voice" (or "verified: keypad" after step 7's keypad).
11. Press Accept, then Join audio at once (an accepted call with no audio goes back to the queue after 15 s). Expect "You are on the call." Talk to the caller.
12. Supervisor window: expect the call on the Live wall with Type "Chat and call". Open it. Expect Verification voice_verified (or strong_verified after the keypad) and the typed question in the transcript, before the call's turns.
13. In Monitor this call, press Listen in. Expect "You are listening. Nobody can hear you." You hear both people; they do not hear you.
14. Press Stop monitoring. Expect Listen in back.

## Reset

1. Desk window: press Hand back to AI. In the wrap-up pick "Resolved" for How did it end, press Save wrap-up.
2. Press Offline. Expect Offline pressed.
3. Customer window: press End call.

Nothing else changes: no card is frozen. If the voice check failed three times and you did not finish the keypad, the PIN on the keypad or the reseed clears the count ([reseed](../reseed-demo-callers.md)).
