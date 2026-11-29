# Decline an offer: do it by hand

One agent declines a chat. The next Ready agent gets it, lets it run out, and is set Away. You need two console windows (one per agent, private windows) and one customer window.

## Before you start

- Logins: `demo-agent-1` and `demo-agent-2` from `secrets/demo-roster.md`. Sign both out everywhere else.
- No agent Ready on any team, no live call, nobody waiting.
- Addresses: customer page http://help.localhost:8901/, console http://127.0.0.1:8900/ ([demo.md, Addresses](../demo.md#addresses)).

## Steps

1. Window A: sign in as `demo-agent-1`, open Desk. Press Away, pick Break, press Go away. Expect "Away: Break".
2. Window B: sign in as `demo-agent-2`, open Desk. Expect "You are offline".
3. Customer window: open Chat with us, press "Talk to a person". Expect an assistant reply, then "Waiting for a person".
4. Window A: press Ready. Within a few seconds expect a Chat offer with Summary "The caller asked for a person." and "Offer ends in".
5. Window A: press Decline. Expect the offer to go, "No one is waiting for you" and Ready still pressed.
6. Window B: press Ready. Expect the same Chat offer.
7. Window B: press nothing. When "Offer ends in" runs out, expect the alert "You are Not ready" with "You missed an offer. Set Ready to take calls again." and Away pressed.
8. Window A gets no new offer for this chat.

## Reset

End the customer chat (End chat, then End chat in the confirm strip). Press Offline in windows A and B.
