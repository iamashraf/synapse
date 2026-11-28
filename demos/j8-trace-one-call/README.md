# j8: Run it and trace one call

> Status: not recorded yet. The spec and `narration.json` are ready. The terminal and console parts pass a fixture dry run; the call and Langfuse parts are live only. Times, the video link and the timing notes are filled in after the first accepted take.

A developer checks a local stack: the start commands, `stack.sh status`, two health routes and the certificate expiries, then glances at the console's Overview page as an admin. They make one voice call on the customer page with a test voice. On the console they find the call, read its flow and version, its path, its trace link and its cost, then press Verify chain on the Audit log. In Langfuse they open the call's trace and read the span names. Five screens in order: terminal, Overview (an admin's console), customer page, console, Langfuse. About 38 lines and 490 words: under 3 minutes of voice, likely 5 to 6 minutes with the call and the waits.

## Who it is for

- Developers and integrators: how to run it, and where to look when a call goes wrong.

## What it shows

| Chapter | Screen | Proof on screen | demo.md features |
|---|---|---|---|
| 1 Start it and check it | Terminal | The three start commands (`setup.sh`, `stack.sh up`, `stack.sh seed`) marked "Not run in this take". Real `stack.sh status` output, every line "running healthy". Real `curl` of `/api/health` (console) and `/api/public/health` (Langfuse, with the local CA), both 200. Real `pki.py status` output: each certificate and its expiry | H2, H3 (read only) |
| 1 Start it and check it | Console, admin with supervisor rights | The Overview page: one card per area (flows, phone numbers, specialist agents, LLM cost, quality, recent audit) and the console health pill. One beat, about 6 s, no chapter card: the line names the seat | G8 |
| 2 Make one call | Customer page | Line "Loans and rates", Call us, "On a call", the test voice's question, the spoken answer, End call, "Call ended" | A4 (as the developer's test call) |
| 3 Find the call | Console, supervisor | Live wall, Ended, the newest row. The call page: Flow `product_line@vN`, the Path card, Trace id and Open trace, the LLM cost panel. The LLM cost page, By role. The Audit log, Verify chain, "Chain verified." | D1, D2, D10, F9, H1 (the link) |
| 4 Read its trace | Langfuse | The trace behind Open trace. The session id (the call id, cut to its last 4 by this video). Spans `agent_session`, `eou_detection`, `llm_node` (clicked) and `function_tool`. A value shown as `[number withheld]` | H1 |

The terminal screens are a plain page drawn by the spec, not a live terminal (accepted by the owner, 2026-11-27). The page, the chapter card and the narration say it shows real output captured during the take. Each one shows a real command and its real output, captured during the take (`execFileSync` from the repo root, read-only commands only: `stack.sh status` runs `podman inspect` and `podman port` on the shared VM), with hex ids and the home folder cut. The start commands are shown and not run: the stack is already up, and a start or a seed changes shared state.

The spec asserts each claim: status exits 0 with every line "running healthy"; both health routes 200; `pki.py status` exits 0 and lists expiries; "On a call", an assistant turn in the call's transcript, "Call ended"; the opened call page is this call's; Flow `product_line@v\d+`; Trace id, Open trace and a cost total present; "Chain verified."; the four span names on the trace; no demo customer id (C2001 to C2003) on the trace page.

Every click is inside a narrated beat (`n.show` or `n.point`). Bare lines: the cold open, the title, the problem, the two call lines (the test voice's question, the answer) and the close.

### Span names

From livekit-agents 1.8.11 (`uv.lock`): `agent_session` (the whole session), `eou_detection` (end of turn, voice only: `voice/audio_recognition.py`), `llm_node` (one model request), `function_tool` (a tool the model called: here the knowledge search or the hand-off from the front door). The task brief's "tools" is `function_tool`. A chat has no `eou_detection`, so the call is voice.

### Masking in traces

Synapse masks every exported string that is not on an allow list (`synapse/tracing.py`, `PLAIN_KEYS`, `mask_text`). Ids and counts pass; text is masked. Run on sample text: "£10,000" becomes "£[number withheld]", a phone number "[number withheld]", and "my customer id is C2001" becomes "my customer id is C[number withheld]"; a card's last four after "ending" becomes "[last four masked]". The session id is the call id, exported as written. There is no user id. The loans answer usually names an amount (the loan bands), so a `[number withheld]` is expected in the `llm_node`. If none is on screen, the spec skips the `l-masked` line and says so: the claim is not narrated without its proof. The cold open does not mention masking for that reason.

## What it does not show

- A first start from a clean machine. The commands are shown; running `up` and `seed` on the shared machine restarts and reseeds services.
- Renewing certificates (`scripts/synapse rotate leaf`). It restarts services and needs the owner's go (demo.md H3). Only `pki.py status` is run.
- The mTLS proof script (`scripts/prove_mtls_compose.py`) and call-state's own health route (`:8800/healthz` needs a client certificate under mTLS; it shows in `stack.sh status`).
- OpenTelemetry and Jaeger (ADR 0130). Their images are not approved; this take never starts them. It shows Langfuse traces only.
- Evals and the red team (H4, they spend model credit), the flow CLI (H5), the States screen (H6), the two flow engines (B5), the provider registry (B6).
- A failing call, and a call's transcript read in Langfuse beyond one `llm_node`.
- The other tenant on the shared Langfuse. The spec stays on `/project/synapse/...` and never opens the organisation or project picker.

## Prerequisites

- The live demo stack, `STACK_DEMO=1 STACK_MTLS=1`, healthy. The local CA trusted by the browser (tutorial 03): the spec's browser contexts do not ignore certificate errors on the Langfuse page.
- `j6` recorded first, or at least its chain setup run: Verify chain must read "verified". The spec checks before its first frame and refuses on "empty". It makes no chain call of its own.
- The roster users `demo-sup-1` and `demo-admin-sup` in `secrets/demo-roster.md` (or `DEMO_ROSTER`): the supervisor role has the Live wall, LLM cost and Audit log; `demo-admin-sup` (admin and supervisor) sees every Overview card.
- The Langfuse admin password in `.secrets/langfuse/admin_password` (or `DEMO_LANGFUSE_PASSWORD_FILE`). The spec reads it from the file into the password field before that screen's marker. It is never printed, logged or filmed.
- The test caller `e2e/demo/wav/caller-loans.wav` (committed). No WAVs to make.
- The approved loan documents in the knowledge base, so the answer cites one.
- Nobody else calling during the take: the spec finds the call as the one new live call.
- Narration clips made first (`scripts/demo_narration.sh j8-trace-one-call`).

## Owner steps

1. Confirm `j6`'s chain setup ran (Verify chain reads "Chain verified." on the Audit log).
2. Nothing else. The take changes no settings and reads no secret except the Langfuse password, by file.

## What the take changes

| Change | Lasts | Clean up |
|---|---|---|
| One voice call record, its trace and its cost rows | For good | None |
| Model calls: the front door, the hand-off, the answer, a summary | | Book them in the demo spend ledger |
| A Langfuse login session for the admin user | Until it expires | None |

## Demo data and masking

Synapse Bank and its callers are fictional. A "Demo data" tag is on screen for the whole video.

- The caller is unverified: no customer id, date of birth or code is spoken or typed.
- Call ids and trace ids are cut to dots plus their last 4 characters on the console and on Langfuse, the moment they are drawn. On the Langfuse screen that cut is this video's blur, not Langfuse's; the narration says so.
- Terminal output: hex ids cut the same way, the home folder shown as `~`. The health bodies are the services' public JSON.
- The Langfuse sign-in happens before that screen's marker, so it is not in the video.

## Open trace under mTLS (fixed)

`scripts/stack.sh` used to default `CONSOLE_TRACE_URL` to `http://127.0.0.1:3000` while Langfuse is served over https with `STACK_MTLS=1`, so Open trace could point at http and not load. Since this branch `up` and `recreate` default it to https under `STACK_MTLS=1` (`console_trace_url`, tested in `tests/test_stack_setup_cmds.py`). The browser follows the link, so only its scheme and host matter. A running console gets the new value only when it is recreated. The spec still opens the link's path on `DEMO_LANGFUSE` and logs a mismatch, so a console started before the fix does not break the take.

## Screen checks at 1280 by 720

From the fixture dry run (frames at each cue plus 1 s):

- The lit Flow row, the Trace box, the LLM cost panel and By role are each in the cut-out; the caption band at the top stays clear.
- The Trace beat lights Trace id to Open trace as one box. When the call has a Trace ref (the fixture call does), that row sits inside the box. A live call has no Trace ref unless the worker sets one.
- On the fixture, the cost panel shows "Cost is not available" (no cost fixture). Live, the spec waits for a cost total.

## Take order

1. `j6` first (or at least its chain setup): it makes the one connector tool call the signed chain needs.
2. Then this take. Before its first frame the spec reads Verify chain and refuses unless it is "verified" (an "empty" chain means `j6` has not run). It makes no chain call of its own (owner ruling, 2026-11-27).
3. No erase or reseed is needed before or after: the caller is unverified and the call changes no bank data.

## Chapters

Filled in after the take (first full frame of each chapter card).

| Time | Chapter |
|---|---|
| tbd | Start it and check it |
| tbd | (inside chapter 1) The Overview page, an admin's console |
| tbd | Make one call |
| tbd | Find the call |
| tbd | Read its trace |

## Trimmed waits

None by editing. Each screen but the last ends on a still card, so the mux can drop its tail (unverified live). The waits fall between screens: the agent's spans reach Langfuse when its session closes, so the spec reloads the trace off camera (up to 4 minutes) before the Langfuse screen's marker. The call's own replies play in full.

## Voices

Narrator: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json). The caller is the committed Kokoro WAV `caller-loans.wav`; the assistant is the stack's Kokoro voice. Both are AI-generated. The call audio is ducked under the narrator by the mux.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh j8-trace-one-call
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 1500; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j8-trace-one-call.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/j8-trace-one-call
D=$DEMO_OUT/j8-trace-one-call
node scripts/demo_narrated_mux.mjs $D demos/j8-trace-one-call/j8-trace-one-call-demo.mp4 \
  --seat terminal=$D/terminal.webm --seat overview=$D/overview.webm --seat caller=$D/caller.webm,$D/call-audio.webm --seat console=$D/console.webm --seat langfuse=$D/langfuse.webm
python3 scripts/check_demo_assets.py
```

Run it from the main checkout: the terminal commands run from the spec's repo root (`scripts/stack.sh`, `.venv/bin/python scripts/pki.py`, `.pki/`).

## Dry run

```sh
cd synapse/console/web && VITE_FIXTURES=1 VITE_FIXTURE_NOW=2026-11-13T14:02:11Z npx vite --host 127.0.0.1 --port 5175 --strictPort
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5175 npx playwright test -c demo/playwright.config.mjs demo/j8-trace-one-call.spec.mjs
```

It runs the terminal screens with "(dry run: not run)" in place of output, then the console screens on the fixture call `g8c4`, and ends on the end card. Passed on 2026-11-27 (2.6 minutes). The customer page and Langfuse are not opened.

## Unverified until the first take

The whole live path, in particular: `stack.sh status` and `pki.py status` output fitting one screen, the browser trusting the local CA for Langfuse, the Langfuse sign-in form's labels ("Email", "Password", "Sign in"), the four span names as text on the trace view, `function_tool` present on a loans call (the front door's hand-off is one), a `[number withheld]` in the clicked `llm_node`, the session id on the trace view, the test voice heard as a rates question, the wall's newest Ended row being this call, the cost total on the call page, the MP4 size. The docs rule's outline approval step was skipped because this was prepared unattended.
