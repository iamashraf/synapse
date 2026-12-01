# Your own settings: do it by hand

These steps repeat the demo without the spec. Addresses are from [demo.md](../demo.md#addresses); logins are in `secrets/demo-roster.md`.

## Steps

1. Create a throwaway supervisor as in users-and-invites (steps 1 to 5), and sign in as them.
2. Open Settings. Expect "Your own password and how the console looks."
3. Under Theme press Dark, then Light. In the top bar press Compact, then Comfortable.
4. Type a wrong Current password and a new password twice. Expect the rules "12 to 256 characters".
5. Press Save password. Expect "The current password is not correct."
6. Press it five more times. Expect "Too many attempts." Wait 15 minutes before using that user again, or disable them.

## Reset

One made-up user (`your-own-xxxxxx`) created by `demo-admin-1` through the API, activated off camera, and disabled by the spec at the end. Five wrong tries lock only that user's bucket for 15 minutes (`synapse/console/throttle.py`). A roster login must never be used here: it would lock for 15 minutes.
