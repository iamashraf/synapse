# It remembers you: do it by hand

You tell the bank a preference in one verified chat, then a later verified chat recalls it. You need two private browser windows for the customer and one console window.

## Before you start

- Login: the supervisor role from `secrets/demo-roster.md`. The customer is Fay Demo (C2006); her Customer ID and date of birth are in `.secrets/demo/seed-callers.env`.
- Addresses: customer page http://help.localhost:8901/, console http://127.0.0.1:8900/ ([demo.md, Addresses](../demo.md#addresses)).
- Fay Demo must not have been erased in the last hour, and must hold no memory yet (see the README, owner steps).

## Steps

1. Console window: sign in as the supervisor and open `/wall`. Keep it open: the wall lists an ended chat only if it was open while the chat was live.
2. Customer window 1: open the customer page. Expect "Not yet verified".
3. Pick the line "Balance and recent activity". In Chat with us, type "What is my balance, please?" and press Enter. Expect a private Customer ID field.
4. Type the Customer ID, press Enter. Expect "[customer ID withheld]" in the chat and a Date of birth field.
5. Type the date of birth, press Enter. Expect "[date of birth withheld]" and the Demo phone panel with a code.
6. Type the code into the One-time code field, press Enter. Expect "We have confirmed it is you", then the balance.
7. Type "One more thing: please send my letters in large print from now on." and press Enter. Expect a reply.
8. Press End chat, then End chat in the confirm strip. Expect "Chat ended".
9. Wait about two minutes: memory is saved in the background after the chat.
10. Customer window 2 (a new private window): open the customer page, pick "Balance and recent activity", ask "Hello again. What is my balance, please?". Verify as in steps 4 to 6 with the new code.
11. After the balance, ask "Do you have a note of how I like my letters sent?". Expect a reply that says large print.
12. End the chat as in step 8.
13. Console window: press Ended on the Live wall and open the first chat. Expect the large-print request in the transcript, with the Customer ID and date of birth shown as withheld.
14. Open the second chat. Expect Verification strong_verified, the letters question and a reply naming large print.

## Reset

A superuser (the owner) erases Fay Demo on `/admin/privacy`, then runs `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh all` ([reseed](../reseed-demo-callers.md)). Until then every verified chat as Fay Demo can recall large print. After the erase, wait an hour before trying again.
