# Studio constructs by hand

The studio holds agents, tools, policies and flows as versioned data. `scripts/seed` does not build these yet, so build them in the console. The click path and the API below call the same console routes.

## What is not seedable yet

| Construct | Why not | Do it by hand in |
|---|---|---|
| Studio agents and flows (with their model gate) | Waits on gate evidence tasks T4 and T5. A script today would record a gate that no eval produced | [Studio agents](#studio-agents-and-gating), [Flows](#studio-flows-and-bindings) |
| Caller-data policy, studio tools, guardrails and policies, templates | Same studio write path, not yet scripted | [The lifecycle](#the-lifecycle) |
| Voice prompts and gating on a model | Gating needs the gate evidence work | [Voice prompts](#voice-prompts) |
| Retrieval settings and knowledge uploads | Not built as seed constructs | [Retrieval settings](#retrieval-settings) |
| Metrics profile | Not built | none |

## Before you start

- The stack is up with `STACK_DEMO=1`, and `scripts/stack.sh studio` has started the studio.
- Sign in as an admin or a flow designer: both hold `studio.build` and `studio.promote`. The operator from `scripts/seed staff` is an admin.
- Agents that search need a running grounding provider ([ground-provider](tech/ground-provider.md)). `scripts/seed knowledge` fills the bank documents the Documents page lists.
- Make the sample agents live before you build anything (below).

### Sample agents first

Call-state pins every file-based line's agents (`flows/entrypoints.json`, such as main and general) from the studio. An agent the studio does not hold makes its line send every call to a person. So make the four sample agents live first:

```sh
scripts/studio_reset.sh base --yes --seed-only   # no wipe; runs the paid gates
```

- It releases `seed/platform/sensitivity/`, `seed/sample-bank/studio/` and `seed/sample-bank/mcp-apps/`. Objects already live are skipped.
- Measured 2026-12-12 on cloud: about 10 minutes and $0.60 for the five agent gates.
- Check: a chat on the general line (+15550100010) answers the opening hours.

The sample bodies are JSON files under `seed/platform/sensitivity/` and `seed/sample-bank/studio/`. Paste a file as the draft body, or write your own.

## The lifecycle

Every studio kind moves through the same steps. The console page for a kind is `/workflows/<kind>/<name>`.

1. Save a draft: `PUT /api/studio/blocks/{kind}/{name}/draft` with `{"body": ...}`. `{name}` must equal the body's `name`. A new draft sends `If-None-Match: *`, a later save `If-Match: "<rev>"`.
2. Publish it: `POST .../publish` with `If-Match: "<draft rev>"`. The result is a version, such as `v001`, with its `sha256`.
3. Run the gate: `POST .../versions/{v}/gate` with `{"confirm": true}`. Read progress at `.../gate/events`.
4. Promote to test: `POST .../versions/{v}/promote/test` with `If-Match: "<sha256>"`.
5. Promote to live: `POST .../versions/{v}/promote/live` with `If-Match: "<sha256>"`.

Sign in first. The password is in `.secrets/seed/console.env`, section `[operator]`.

```sh
C=http://127.0.0.1:8900
PW=$(awk -F'\t' '/^\[operator\]/{s=1;next} /^\[/{s=0} s&&$1=="user"{print $3}' .secrets/seed/console.env)   # prints nothing
jq -n --arg u seed-operator --arg p "$PW" '{username:$u,password:$p}' \
  | curl -s -c jar -H "Origin: $C" -H 'Content-Type: application/json' --data @- $C/api/login   # 204
CSRF=$(curl -s -b jar $C/api/me | jq -r .csrf)
```

```sh
B=$C/api/studio/blocks/sensitivity/sensitivity
jq '{body:.}' seed/platform/sensitivity/001.json | curl ... -X PUT -H 'If-None-Match: *' --data @- $B/draft
curl ... -X POST -H 'If-Match: "1"' $B/publish            # note the sha256
curl ... -X POST -d '{"confirm":true}' $B/versions/v001/gate
curl ... -X POST -H "If-Match: \"$SHA\"" $B/versions/v001/promote/test
curl ... -X POST -H "If-Match: \"$SHA\"" $B/versions/v001/promote/live
```

`curl ...` stands for a signed-in session: the cookie jar (`-b jar`), an `Origin` header, an `X-CSRF-Token` header and `Content-Type: application/json`. A step can answer `step_up_required` with a `challenge`. The console page asks for the password. Over the API, `POST /api/studio/stepup` with `{"password": ..., "challenge": ...}`, then repeat the same request. The console allows 30 changing calls a minute per session, so a long run waits.

Check: `GET $B/versions` shows the version with its state, and the Workflows page shows it live.

## Caller-data policy

The kind is `sensitivity`. It says what caller data agents may see and keep, and every agent is gated against it. The two sample versions are `seed/platform/sensitivity/001.json` and `002.json`.

## Studio tools, guardrails, policies, templates

- Studio tools (kind `tool`): a new tool an agent can grant, backed by `http` (the `crm` or `delivery` demo app), `sql`, `system` or `mcp`. The built-in tools (`search_knowledge`, `check_balance` and the rest) exist already and cannot be drafted (`P51`, "not a built-in edit"). An agent grants them by name. An `integer` result field may set `route_above`. A whole number above it is withheld from the model and fires the flow's `over_limit` edge (see [human in the loop](3-human-in-the-loop.md)).
- Guardrails and policies (kinds `guardrail`, `policy`): rules checked on every turn, and tool limits. The Policies page covers answer search. The rest are on Workflows.
- Templates (kind `template`): reusable flow steps (`say_then`, `end_call`, `choice_menu`, `confirmed_action`, `lookup_then`), not prompt text. A `line` param is a fixed line id such as `GREETING`.

There is no sample file for these kinds. `GET .../schema` gives the schema, the choices and a starter body. Bodies that pass the gate:

```json
{"name":"past_calls","impl":"past_calls","backend":"http","title":"Caller's recent calls",
 "config":{"min_tier":"voice_verified","max_calls":2},
 "http":{"app":"crm","method":"GET","path":"/customers/{customer_id}/past-calls","params":[],"items":"calls",
  "result":[{"name":"date","type":"string","data_class":"personal"},{"name":"reason","type":"string","data_class":"personal"},
            {"name":"outcome","type":"string","data_class":"personal"}],"read_back":"","timeout":2.0}}
```

```json
{"name":"help_guard","title":"General help guard","screen":"standard","verdict_gate":"state_changing",
 "extra_masks":["email","phone"],"blocked_topics":["investment_advice","legal_advice"],"refusal":"cannot_advise",
 "max_reply_sentences":3,"escalate_on":["sentiment_negative_twice"],"knowledge":{"citations":"required","max_passages":3}}
```

```json
{"name":"help_limits","title":"General help limits","scope":{"agents":["hand_help"],"flows":[]},
 "constraints":[{"kind":"deny","action":"bank.order_card"},{"kind":"max_calls","action":"bank.get_balance","n":2}]}
```

```json
{"name":"greet_then","title":"Greet, then go on","kind":"say_then","params":{"line":"GREETING","required":false,"timeout_s":15}}
```

- A tool that reads the caller's own data (`{customer_id}`) or writes needs `min_tier` `voice_verified` or higher.
- Every result field needs a `data_class`: `personal` or `public`.

## Studio agents and gating

An agent is a prompt, tools, a guardrail and test scenarios as data. The gate runs its scenarios on the model the stack uses. On the cloud profile this costs money and takes minutes per agent (not timed).

1. Do the five lifecycle steps for kind `agent`. Samples: `seed/sample-bank/studio/agent/*.json`.
2. Before promote to live, read the impact (`GET /api/studio/blocks/agent/{name}/impact`) and confirm it (`POST .../impact-seen?version=v002`). Without it, live answers `shared_impact_unseen`.
3. The gate is queued. Poll `GET .../versions/{v}/gate` until `status` is `passed` or `failed`. A failed scenario shows its reply and the judge's reason under `report.scenarios`. Each scenario must pass 3 runs of 3. Measured 2026-12-12: about 5 minutes and $0.19 per gate for `general_help`.
4. A profile switch needs a new gate for that model.

Routing intents must be unique. A copy of a sample agent fails the other agent's gate with `intent_overlap`: give the copy its own `routing.menu` and five `intents_yes`.

| Field | What it does | Rules |
|---|---|---|
| `transfer_line` | Code says it when a caller is transferred to this agent. The new agent's answer waits for it, so keep it to about 1.5 s of audio (about 35 characters). Unset: `Connecting you to the <title> team.`, or `Taking you back to the main menu.` for the front door. | Optional. One sentence ending in a full stop, at most 80 characters. No digits, no placeholders, no promise of an outcome. |

A flow pins the agent versions it was published with. After a new agent version goes live, the old one retires and call-state drops every line whose flow pins it (`binding/<line> agent_unpinned` in `scripts/stack.sh logs callstate`). The impact step lists those flows. For each one, publish the same flow body again (a new version pins the live agent), then publish its binding with the new flow `version`.

Check: the gate shows `passed` and the agent is live.

## Studio flows and bindings

A flow routes a call between agents. A binding puts a flow on a line. Build the flow on the Builder page (`/builder/flows/<name>`), or save the body below with the lifecycle. Then run the lifecycle for kinds `flow` and `binding`. This needs live agents. Lines in `flows/entrypoints.json` are a separate, file-based store.

```json
{"schema":1,"flow":"hand_help_line","description":"hand_help answers from the documents. Callers can ask for a person.","start":"help",
 "steps":{"help":{"type":"agent","agent":"hand_help","entry_line":"GREETING","tools":["search_knowledge"],"max_turns":200,"timeout_s":1800,
                  "on":{"handoff_human":"human","timeout":"bye","max_turns":"bye"}},
          "human":{"type":"escalate","queue":"general"},"bye":{"type":"end"}}}
```

The binding's name is its `line`. Pick a number no other line uses (`flows/entrypoints.json` holds +15550100001 to +15550100012):

```json
{"line":"hand_help","label":"Hand-built help","number":"+15550100020","flow":"hand_help_line","version":"v001","exposure":"public"}
```

Check: `GET /api/studio/lines` lists the line.

### Try the line

- Chat: open the customer page (`http://help.localhost:8901`) and dial the number. Over the API, send header `X-Synapse-Customer: 1` and `Origin: http://help.localhost:8901`:

  ```sh
  curl ... -X POST -d '{"to_number":"+15550100020","channel":"chat"}' $U/customer/session
  curl ... -N $U/customer/events &          # the transcript, as server-sent events
  curl ... -X POST -d '{"text":"What are your opening hours?"}' $U/customer/chat/messages
  ```

- Voice, headless: `cd e2e && node line-call.mjs +15550100020 "What are your opening hours?"`. It dials the number, speaks each turn with the stack's text-to-speech, prints the agent's replies and exits 0 when every turn got one.
- Staff: the Caller simulator (`/simulator`) lists studio lines (`POST /api/sim/calls` with `{"line":"hand_help","channel":"chat"}` or `"voice"`).
- The customer page's line menu lists only the file-based lines (`LINES` in `synapse/customer/routes_table.py`). A studio line is reached by its number.

## Build by chat

The studio assistant builds drafts from a plain request. It needs the studio profile (`scripts/stack.sh studio`) and admin. It proposes, you accept: nothing goes live from the chat. Its spend counts against the `assistant` budget.

1. Open a session on the Builder chat page (`/builder`), or `POST /api/studio/chat/sessions` with `{}`.
2. Send the request: `POST .../sessions/{s}/messages` with `{"text": "Build a new flow named chat_help_line. Callers are greeted, then the live hand_help agent answers with search_knowledge. A request for a person goes to the general queue. Timeout or max turns ends the call."}`.
3. Read the reply: `GET .../sessions/{s}/messages`. A turn takes seconds.
4. Read the proposal: `GET .../sessions/{s}/proposals`. Each change has an id (`c0`, `c1`, ...).
5. Accept it: `POST .../proposals/{p}/accept` with `{"change_ids": ["c0", ...], "if_match_rev": 0}` (0 for a new draft, else the draft's rev). This saves the draft.
6. Run the lifecycle from step 2 (publish), then bind it to a line.

The assistant refuses a message that holds a secret, such as a PIN or a long digit run.

## Voice prompts

Voice agents are studio agents. Each carries its own prompt, and the studio's agent eval gates it. `prompts/registry.json` holds only the observer prompts, so its gate and `regate` do not apply to voice agents. Promote a version on the Prompts page (`/prompts`), or `POST /api/prompts/{agent}/versions/{v}/promote`.

On the local profile you can record a grade for an observer prompt on the local model. Run the held-out and red-team sets, read the result, then record it:

```sh
.venv/bin/python -m synapse.providers probe ollama-t2
.venv/bin/python -m synapse.evals.regate AGENT --provider ollama-t2 --held-out pass --red-team pass
```

`regate` records the outcome you pass in. It does not run the sets, so pass `fail` when a set failed. Check: `.venv/bin/python -m synapse.providers status`.

## Retrieval settings

Retrieval settings are per-agent answer options: `top_k` (1 to 6), `min_score` (raises the refusal gate), and `temperature` or `top_p` (one of them, and only for a model that accepts it). Ranking, chunking and caching belong to the grounding provider, so they are not settings. Set them on the Answer search page (`/policies`), or `PUT /api/retrieval/settings/{agent}` with the whole settings object. `GET /api/retrieval/settings` lists every agent's current settings to start from. The guardrail's `knowledge.max_passages` then caps what the agent shows. The agent must grant `search_knowledge`, so build the agent first. Knowledge uploads are on the Documents page.
