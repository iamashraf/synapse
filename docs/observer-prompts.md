# Making the observer's prompts active

The observer service (`python -m synapse.control`) starts with the stack in both model profiles. It runs five prompts from the registry: `sentiment`, `guardrail`, `quality`, `supervisor` and the post-call `reviewer`. A person must gate and promote each prompt before it runs.

Check `prompts/registry.json` for which versions are active. A prompt with `candidate` state and no active version has not been gated yet.

## What happens without an active prompt

Each observer loads on its own. One with no active prompt still reads the feed and reports `no_prompt` for every line it was due to judge. The others run.

- The log says `observer <name> has no active prompt` once at start.
- The call's Explain drawer shows that observer as "no active prompt".
- No model is called for it.

## Steps

Gate and promote the prompt with the steps in [prompt-releases.md](prompt-releases.md#gate-a-candidate). Use the `observer_sets` command in step 2. Then rebuild the image (it carries `prompts/`) and recreate the observer.

The reviewer's case answers are rulings written before any model run. Expect to tune them or the prompt on the first gate.
