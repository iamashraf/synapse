# Switch call routing: do it by hand

A supervisor changes the routing mode, after a confirm, then changes it back. You need one console window.

## Before you start

- Login: `demo-sup-1` from `secrets/demo-roster.md`. Address: console http://127.0.0.1:8900/ ([demo.md, Addresses](../demo.md#addresses)).
- The mode is Round robin and no call is live.

## Steps

1. Sign in as the supervisor and press Settings in the menu. Expect the panel "Call routing" and "Round robin (Current)".
2. Pick Rules. Press Change routing mode. Expect the dialog "Change routing mode?": "Routing changes from Round robin to Rules. It applies to the next call handed to staff."
3. Press Cancel. Expect Round robin still marked Current.
4. Press Change routing mode again, then "Switch to Rules". Expect Rules (Current) and "Last changed by ... on ...".
5. Pick Round robin, press Change routing mode, then "Switch to Round robin". Expect Round robin (Current).

## Reset

Step 5 is the reset. If you stop early, repeat it.
