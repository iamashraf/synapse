# Studio constructs by hand

The studio holds agents, tools, policies and flows as versioned data. `scripts/seed` does not build these yet, so you build them in the console. Both the click path and the API below call the same console routes.

## What is not seedable yet

| Construct | Why not | Do it by hand in |
|---|---|---|
| Studio agents and flows (with their model gate) | Waits on gate evidence tasks T4 and T5. A script today would record a gate that no eval produced | [Studio agents](#studio-agents-and-gating), [Flows](#studio-flows-and-bindings) |
| Caller-data policy, studio tools, guardrails and policies, templates | Same studio write path, not yet scripted | [The lifecycle](#the-lifecycle) |
| Voice prompts and gating on a model | Gating needs the gate evidence work | [Voice prompts](#voice-prompts) |
| Retrieval settings and knowledge uploads | Not built as seed constructs | [Retrieval settings](#retrieval-settings) and 7.8 in the guide |
| Metrics profile | Not built. Nothing in this guide uses it | none |

There is no model mapping field and no single-sign-on login in this version.

## Before you start

- The stack is up with `STACK_DEMO=1`, and `scripts/stack.sh studio` has started the studio.
- Sign in as an admin or a flow designer: they hold `studio.build` and `studio.promote`. `seed-operator` from 7.1 is an admin.
- Studio tools need console tools (7.3). Agents that search need the corpus (7.8).

The sample bodies are JSON files under `seed/platform/sensitivity/` and `seed/sample-bank/studio/`. Paste a file as the draft body, or write your own.

## The lifecycle

Every studio kind moves through the same steps. The console page for a kind is `/workflows/<kind>/<name>`.

1. Save a draft: `PUT /api/studio/blocks/{kind}/{name}/draft`.
2. Publish it: `POST .../publish`. The result is a version, such as `v001`.
3. Run the gate: `POST .../versions/{v}/gate`. Read progress at `.../gate/events`.
4. Promote to test: `POST .../versions/{v}/promote/test`.
5. Promote to live: `POST .../versions/{v}/promote/live`.

```sh
B=$C/api/studio/blocks/sensitivity/policy
curl ... -X PUT -d @seed/platform/sensitivity/001.json $B/draft
curl ... -X POST $B/publish
curl ... -X POST $B/versions/v001/gate
curl ... -X POST $B/versions/v001/promote/test
curl ... -X POST $B/versions/v001/promote/live
```

`curl ...` stands for the sign-in options in part 7 of the guide (`-b jar`, `Origin`, `X-CSRF-Token`). A step can ask for step-up confirmation. The console page asks for it; the API route is `POST /api/studio/stepup`. The console allows 30 changing calls a minute per session, so a long run waits.

Check: `GET $B/versions` shows the version with its state, and the Workflows page shows it live.

## Caller-data policy

The kind is `sensitivity`. It says what caller data agents may see and keep, and every agent is gated against it. The two sample versions are `seed/platform/sensitivity/001.json` and `002.json`. Needs: 7.1.

## Studio tools, guardrails, policies, templates

- Studio tools (kind `tool`): the tool an agent binds to. It needs a registered console tool from 7.3. Needs: 7.3 and the caller-data policy.
- Guardrails and policies (kinds `guardrail`, `policy`): rules checked on every turn, and tool limits. The Policies page covers answer search; the rest are on Workflows.
- Templates (kind `template`): prompt text agents share.

There is no sample file for guardrails, policies or templates. Write the body in the editor; the page shows the schema for the kind (`GET .../schema`).

## Studio agents and gating

An agent is a prompt, tools, a guardrail and test scenarios as data. The gate runs its scenarios on the model the stack uses. On the cloud profile this costs money and takes minutes per agent; this guide has not timed it.

1. Do the five lifecycle steps for kind `agent`. Samples: `seed/sample-bank/studio/agent/*.json`.
2. Before promote to live, read the impact (`GET /api/studio/blocks/agent/{name}/impact`) and confirm it (`POST .../impact-seen`).
3. A profile switch needs a new gate for that model.

Check: the gate shows `passed` and the agent is live.

## Studio flows and bindings

A flow routes a call between agents. A binding puts a flow on a line. Build the flow on the Builder page (`/builder/flows/<name>`), then run the lifecycle for kinds `flow` and `binding`. Needs: gated agents. The lines in 7.13 are a separate, file-based store.

## Voice prompts

Voice prompts are the registry agents in `prompts/`. Promote a version on the Prompts page (`/prompts`), or `POST /api/prompts/{agent}/versions/{v}/promote`. A new clone has the seed release only:

```sh
.venv/bin/python -m synapse.prompts.states record-seed AGENT --reason TEXT
```

On the local profile, grade each voice agent for the local model. Run the held-out and red-team sets, read the result, then record it:

```sh
.venv/bin/python -m synapse.providers probe ollama-t2
.venv/bin/python -m synapse.evals.regate AGENT --provider ollama-t2 --held-out pass --red-team pass
```

`regate` records the outcome you pass in. It does not run the sets, so pass `fail` when a set failed. Check: `.venv/bin/python -m synapse.providers status`.

## Retrieval settings

Retrieval settings are per-agent search options. On the Answer search page (`/policies`), or `PUT /api/retrieval/settings/{agent}`. The agent must grant `search_knowledge`, so build the agent first. Knowledge uploads are on the Documents page (see 7.8).
