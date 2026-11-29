# Lost card by voice: do it by hand

You report a lost card on a voice call, prove who you are by voice, and freeze the card. Then you read the call on the supervisor's call page. You need two browser windows and a microphone.

## Before you start

- Logins: the supervisor role from `secrets/demo-roster.md`. The customer is Ana Demo; her values are in `.secrets/demo/seed-callers.env`.
- Addresses: customer page http://help.localhost:8901/, console http://127.0.0.1:8900/ ([demo.md, Addresses](../demo.md#addresses)).
- No other call may be live. Ana Demo's debit card must be active.
- Your own voice will not match Ana Demo's voiceprint (it was enrolled from a synthetic voice). Expect "That didn't match" and then the keypad in step 5. The rest is the same.
- This freezes the card for good. The owner reseeds afterwards ([reseed](../reseed-demo-callers.md)).

## Steps

1. Customer window: open the customer page. Expect the status "Not yet verified".
2. In Call us, pick the line "Lost or stolen card". Press Call us and allow the microphone. Expect "On a call".
3. Expect the greeting: "Hello, you're through to Synapse Bank. How can I help today?"
4. Say "Hi, I lost my debit card." Expect "To verify you by voice, please say your customer I D."
5. Say Ana Demo's ID, one character at a time. With the enrolled voice, expect "We have confirmed it is you.", the status "Partly verified" and next to it "Your voice matches.". With your own voice, expect "That didn't match" up to three times, then the PIN keypad: type the Customer ID, the card's last 4 digits and the PIN, press Send PIN, and say "Done."
6. Expect "Sure, I'll put you through to the team for cards, balances and recent transactions." If the assistant asks what you need, say "Please freeze my debit card."
7. Expect the read-back "I'll freeze your debit card ending" and its last four digits, then "Shall I go ahead?". While it is still speaking, say "Yes." Expect nothing to happen: the question plays to its end and no answer is taken.
8. When the question has ended, say "Yes, freeze it." Expect "Done. Your debit card ending" and the digits, then "is now frozen."
9. Press End call. Expect "Call ended".
10. Console window: sign in as the supervisor. Open `/wall`, press the filter Ended and open the newest call (the wall lists an ended call only if it was open while the call was live; otherwise open `/wall/<call id>`).
11. Expect Verification voice_verified (strong_verified after the keypad). In the transcript, expect the read-back and one caller turn after it: "Yes, freeze it."
12. In Account actions, expect three rows Done: Freeze read back, Caller confirmed the freeze, Card frozen.

## Reset

The card stays frozen. The owner erases C2001 on `/admin/privacy` and runs `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh` ([reseed](../reseed-demo-callers.md)).
