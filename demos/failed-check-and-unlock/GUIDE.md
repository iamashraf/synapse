# Failed check and unlock: do it by hand

Wrong dates of birth lock a customer's date check without telling them. A supervisor lifts the lock, and the customer gets through. You need private browser windows for the customer and one console window.

## Before you start

- Login: the supervisor role from `secrets/demo-roster.md`. The customer is Bo Demo (C2002); the Customer ID is in `.secrets/demo/seed-callers.env`.
- The date on file for Bo Demo is `DECOY_DOB` in `synapse/callstate/demo_seed.py`. The date in the seed file is wrong on purpose.
- Addresses: customer page http://help.localhost:8901/, console http://127.0.0.1:8900/ ([demo.md, Addresses](../demo.md#addresses)).

## Steps

1. Make the lock. In a private window, open the customer page, pick "Balance and recent activity", type "What is my balance, please?" and press Enter.
2. Type the Customer ID in the private field, press Enter. Expect "[customer ID withheld]" and a Date of birth field.
3. Type a wrong date, such as 1970-01-01, and press Enter. Expect "That didn't match. Please type your date of birth once more." Do it three times; the third gives "I couldn't confirm who you are, so I can't continue with that request."
4. Press End chat, then End chat in the confirm strip. Repeat steps 1 to 4 in a new window with two wrong dates. Five wrong dates in a day lock the check.
5. New private window: the same line and question, the Customer ID, then a wrong date. Expect the retry line.
6. Type the date on file. Expect the same retry line, "Not yet verified", and no Demo phone panel. End the chat.
7. Console window: sign in as the supervisor and open Customer locks.
8. Type the Customer ID, press Check. Expect "Date of birth" with "Locked".
9. Press Unlock in that row. Expect the dialog "Unlock date of birth for ...?" and "This is recorded in the audit log."
10. Type the Customer ID again in "Type the customer ID again", press Unlock. Expect "Unlocked."
11. New private window: the same line and question, the Customer ID, then the date on file. Expect the Demo phone panel with a code.
12. Type the code in the One-time code field, press Enter. Expect "We have confirmed it is you". End the chat.

## Reset

Nothing to reset after step 12: the unlock and the verified chat clear the failure log. If you stop after step 6, lift the lock with steps 7 to 10.
