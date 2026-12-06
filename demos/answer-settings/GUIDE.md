# Answer settings: do it by hand

These steps repeat the demo by hand in the console as the admin.

## Before you start

- The demo stack is up. Sign in as the admin (`secrets/demo-roster.md`).
- No one is asking knowledge questions: a saved change applies to the next one.

## Steps

1. Open http://127.0.0.1:8900/policies. Expect a General help panel and a Products and loans panel. Note General help's Passages per answer and Citations.
2. Expect no Temperature or Top-p field: the model that answers (Claude) does not take them.
3. On Products and loans read the Citations field. Expect it disabled with "Always required here".
4. On General help set Passages per answer to a different number from 1 to 6. Press Save settings for General help. Expect "General help settings saved."
5. Type 9 in Passages per answer and press Save. Expect "Passages per answer must be a whole number from 1 to 6."
6. Type the original value from step 1 back and press Save. Reload. Expect the original value.

## Reset

Step 6 is the reset. Check the values against step 1.
