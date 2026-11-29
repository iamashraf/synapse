# PIN on the keypad: do it by hand

You call, the voice check fails, and you prove who you are with the PIN keypad. Then you read the call on the supervisor's call page. You need two browser windows and a microphone.

## Before you start

- Logins: the supervisor role from `secrets/demo-roster.md`. The customer is Bo Demo (C2002); his ID, PIN and card's last 4 are in `.secrets/demo/seed-callers.env`.
- Addresses: customer page http://help.localhost:8901/, console http://127.0.0.1:8900/ ([demo.md, Addresses](../demo.md#addresses)).
- No other call may be live.
- Type the PIN with the keyboard, not by clicking the digit buttons, if anyone can see your screen.

## Steps

1. Customer window: open the customer page. Expect the status "Not yet verified".
2. In Call us, pick the line "Balance and recent activity". Press Call us and allow the microphone. Expect "On a call" and the greeting.
3. Say "What is my balance, please?" Expect "To verify you by voice, please say your customer I D."
4. Say Bo Demo's ID, one character at a time. Expect "That didn't match. Please say your customer I D once more."
5. Say it twice more. After the third try, expect "I couldn't verify you by voice." and the keypad steps: "Tap Enter PIN on the page, then type your customer ID, your card's last four digits and your PIN, press Send PIN, then tell me when you're done. Don't say them aloud."
6. Expect the keypad "Enter your PIN on this keypad" to open by itself, with "These keys go straight to the bank, not to the chat, the assistant or our staff." If it does not, press Enter PIN.
7. Type the Customer ID and the "Last 4 digits of your card". Both show as dots.
8. Type the PIN. Expect only dots and "4 digits entered". Press Send PIN.
9. Expect the keypad to close and the status "We have confirmed it is you". A wrong PIN shows "That PIN did not match" and the pad opens again.
10. Say "Done." Expect the assistant to carry on. Press End call. Expect "Call ended".
11. Console window: sign in as the supervisor. Open `/wall`, press Ended and open the newest call (or `/wall/<call id>`).
12. Expect Verification strong_verified. In Refused attempts, expect Voice match rows, Refused. In the transcript, expect `[customer ID]` where the ID was said, and no PIN.

## Reset

Nothing to reset: no card changes, and the right PIN clears the PIN count. Three wrong PINs lock C2002 until a supervisor unlocks it or 24 h pass.
