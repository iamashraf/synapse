# An upset caller is coached: do it by hand

Conditional: on main the observer writes nothing to Langfuse and sends no coach note (README, "Blocked by code"). These steps work only after that is wired and the owner has started the `observer` profile.

## Before you start

- Logins: the supervisor role from `secrets/demo-roster.md`; Langfuse `admin@synapse.local` with the password in `.secrets/langfuse/admin_password`.
- Addresses: customer page http://help.localhost:8901/, console http://127.0.0.1:8900/, Langfuse https://127.0.0.1:3000/ ([demo.md, Addresses](../demo.md#addresses)).
- A microphone, or a headset. Use made-up words only.

## Steps

1. Customer page: in Call us, pick "Branch hours and fees" and press Call us. Expect "On a call" and a greeting.
2. Say: "I've been charged a fee again, and nobody has explained why." Wait for the reply.
3. Say: "This is the third time I've called. I'm really fed up." Wait for the reply.
4. Say: "Just tell me why you took my money." Wait for the reply, then press End call.
5. Console: sign in as the supervisor, open Live wall, press Ended, open the call. Expect your lines on the Transcript and the assistant's replies.
6. Langfuse: sign in, stay on project `synapse`, and open Sessions. Open the session named by the call's ID.
7. Expect a score `observer.sentiment` with a value such as frustrated or angry, and a score `supervisor.intervention` with the value `coach`.

## Reset

None for the call. The owner stops the `observer` service afterwards: it spends model credit on every caller line.
