# Typed secret refused: do it by hand

These steps repeat the demo without the spec. You need two browser windows: one for the customer, one for the supervisor. Addresses are from [demo.md](../demo.md#addresses).

## Before you start

- The demo stack is up.
- The supervisor login is in `secrets/demo-roster.md`.
- No caller id is needed. Use only the made-up number below, never a real card.

## Steps

1. In the supervisor window, open http://127.0.0.1:8900/ and sign in with the supervisor login. Open Live wall (`/wall`). Leave it open: the wall lists an ended call only if it was open while the call was live.
2. In the customer window, open http://help.localhost:8901/.
3. In Call us, under "What is your call about?", tick "Branch hours and fees". This line asks for no private details.
4. Under the Message box, read the hint "Never type your PIN or card number in chat."
5. Type `My card number is 1234 5678 9012 3456` in the Message box and press Enter. Expect the alert "Message not sent" with "We could not send that message. Check it for private details such as card numbers and try again."
6. Expect no message in the chat. The text is still in the box.
7. Press Try again. Expect the alert to close.
8. Clear the box. Type `When is a branch open on Saturday?` and press Enter. Expect your message, then an answer.
9. Press End chat, then End chat again in the confirm strip. Expect "Chat ended".
10. In the supervisor window, press the filter Ended. Expect the chat at the top, type Chat. Open it.
11. In the transcript, expect the question. Expect no line with "My card number is" and none of the card's digits.

## Reset

Nothing to reset. No caller id is used and no bank row changes.
