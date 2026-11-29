# Prompt releases and feedback

The console's Prompts screen shows each agent's prompt versions, the evidence about them and staff feedback. An admin
releases a gated candidate or rolls back from there. The rules are in [ADR 0157](decisions/0157-prompt-releases-are-person-gated.md).

## Who can do what

| Role | Sees versions and evidence | Adds feedback | Promotes and rolls back |
|---|---|---|---|
| supervisor | yes | yes | no |
| admin | yes | yes | yes, with a password re-check |

## Release a candidate

1. Gate it and record the report on the candidate. This calls a model and costs cents:

   ```sh
   .venv/bin/python -m synapse.evals.promote lost_card v008 --held-out pass --red-team pass --record-only
   ```

   The improvement loop records its gate the same way when it stops at `candidate`.
2. Commit `prompts/registry.json`.
3. On the Prompts screen, open the agent and press Promote on the candidate. Give a reason, then re-enter your password.
4. A safety-critical version (a guard or citation prompt, or a frozen-block change) waits for a second admin. They press
   "Approve and release" and re-enter their own password.

The button stays disabled with the reason when the stored gate no longer matches the files on disk.

## Pending rollout

Agents read prompts from the app image, so a release does not reach callers by itself. The screen shows the registry's
active version next to the running version. When they differ:

1. Commit `prompts/registry.json`.
2. Rebuild the app image and restart the agents (`scripts/stack.sh`).

## Roll back

Press Roll back on the active version. The previous live version becomes active again. The newer one becomes `retired`, or
`rejected` if you choose that. You re-enter your password; no second admin is needed.

## Evidence shown, and what is missing

| Shown | Source |
|---|---|
| Calls, refusals, hand-offs, guard flags, calls a person handled, end reasons | call-state audit rows that carry the prompt version (newest 4 MB of the log) |
| Example calls with a refusal, guard flag or person | the same rows, as links to the call page |
| Scorecard tally | the Quality screen's scorecards for those calls |
| Gate result, models passed, scores, tokens, lineage | `prompts/registry.json` |
| Feedback | `review_feedback` in the console database |

Not shown yet: observer verdicts (not stored), caller ratings per version, and calls made before audit rows carried the
prompt version.
