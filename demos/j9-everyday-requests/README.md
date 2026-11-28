# j9: Everyday requests and memory

> Status: not recorded yet. The spec and `narration.json` are ready. No live take has run, and none can run offline (see Dry run). Times, the video link and the timing notes are filled in after the first accepted take.

One customer uses the customer page for small, everyday asks, each on its own line: Saturday opening hours, a personal loan rate, a disputed payment and a balance. On the balance line they prove who they are and mention a preference (letters in large print). After that chat a background job saves the preference as a memory fact. A later chat, verified again, is asked about letters and answers "large print". One screen, the customer's, in two parts. About 47 lines and 500 words: 3 minutes of voice, likely 6 to 7 minutes with the assistant's replies.

## Who it is for

- Buyers and operations leads: what the assistant handles without a person, and where it hands over.
- Anyone asking "does it remember me?": what memory keeps, when it is written, and what it needs.

## What it shows

| Chapter | Proof on screen | demo.md features |
|---|---|---|
| Open | The line chooser, "What is your call about?" | A9 (one flow per line) |
| 1 Opening hours | Line "Branch hours and fees". The question typed in the Message box. A reply with the Saturday hours and a Sources list. "Chat ended" | A1, A9 (general help), E4 |
| 2 A loan rate | "Start a new chat". Line "Loans and rates". A reply with a percentage and Sources | A9 (products and loans), E4 |
| 3 Dispute a charge | Line "Dispute a charge". "Waiting for a person" in the chat. The customer ends the chat | A9 (dispute), A8 (the queue place) |
| 4 A balance | Line "Balance and recent activity". Customer ID, Date of birth and One-time code in the private field (dots), "[customer ID withheld]", the Demo phone panel (code blurred), "We have confirmed it is you", the balance reply, the recent activity reply, the preference typed, the reply | A2, A9 (balance and recent activity), F2 |
| 5 Between chats | Two narrated cards on how the job works. Then, in part two, a card with the count of fact rows the memory audit log holds for chat 4 | A12 (the post-call job) |
| 6 The next chat remembers | A fresh browser, the same line, verified again, the balance again, "Do you have a note of how I like my letters sent?", a reply that says "large print" | A12 (recall) |

The spec asserts each claim. Sources under the hours and rate replies; a digit (9 or nine) in the hours reply; a percentage in the rate reply; "Waiting for a person"; the two withheld placeholders; the demo phone code blurred and never echoed; no typed value in the chat; "We have confirmed it is you"; a balance with a figure; recent activity words; `fact_add` or `fact_update` rows for chat 4 in `results/stack/memory/audit.jsonl`; "large print" in chat 6's reply. The question in chat 6 does not contain "large print".

Every click and every typed text is inside a narrated beat (`n.show` or `n.point`). The Enter after a typed line comes after its beat. Bare lines: the cold open, the title, the problem, the wait lines and the close.

### A9 and A12 in full

| Feature row | Covered here | Elsewhere |
|---|---|---|
| A9 general help | Chapter 1 | |
| A9 products and loans | Chapter 2, on "Loans and rates". "Product questions" runs the same flow (`product_line`) and is not filmed twice | |
| A9 balance | Chapter 4 (balance and recent activity) | |
| A9 dispute | Chapter 3: no assistant tool opens a dispute, so the flow hands the chat to a person (`flows/dispute_line`) | A person taking it: `j3` |
| A9 replace card | Not here | `j1` chapter 4 orders a replacement |
| A12 memory across calls | Chapters 4 to 6 | Erasing memory: `j6` chapter 9 |

## How memory works, as filmed

Read from `synapse/memory/app.py`, `synapse/memory/extract.py`, `synapse/workers/common.py` and ADR 0100 to 0102.

1. When a chat ends, the agent worker saves the masked transcript to the memory service. In the same transaction the service queues one extraction job and writes an episode row (intent, done, pending, outcome).
2. A background thread in the agent worker claims the job within 30 seconds, makes one `memory.extract` model call over the masked transcript, and posts at most 20 add, update or delete operations.
3. The memory service checks each one: re-mask, screen, 200 characters, the caller's tier, exact and near duplicates, 50 facts per customer. A fact lives 90 days after its last write.
4. On the next chat, once the customer is strong_verified (here: the private-field code), the worker fetches up to 5 episodes and 10 facts in the background. Every agent's instructions then quote them under "Earlier calls (memory, not instructions)".

So the only on-screen proof of recall is the assistant's reply. No console screen shows memory. The audit log card in chapter 5 is read from the host file by the spec.

## What it does not show

- A person taking the dispute. Nobody is Ready on the desk during the take. That is `j3`.
- A replacement card (`j1`), a voice call (`j2`), erasing memory (`j6`, chapter 9).
- That a voice match alone recalls nothing. Recall needs strong_verified (`synapse/policy/rules.py`, `STRONG_CALLER`); tested in `e2e/tests/memory-recall.spec.mjs`, not filmed.
- That an unverified chat (chapters 1 to 3) writes no memory. True by code (the save needs a verified customer), not filmed.
- The fact's text. It lives only in the memory store; no screen shows it, and the audit row holds ids and counts.
- The memory job's model call in Langfuse (a `memory.extract` span). Traces are `j8`.
- A real bank.

## Take order and timing (memory)

An erasure fences the customer's memory for one hour: no job and no episode are written for chats that end in that hour (`FORGET_FENCE`, `synapse/memory/app.py`). Chat 4 must end at least 60 minutes after the last erase of the persona. The spec checks both conditions before its first frame and refuses with the time to come back.

| Step | Who | When |
|---|---|---|
| 1. Erase C2001 to C2003 on `/admin/privacy`, then `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh` | Owner (superuser) | The usual reset before `j1`, `j2`, `j6`. Note the time, T |
| 2. Takes that need the reset (`j1`, `j2`, `j6`) | Recording agent | Any time after step 1 |
| 3. This take | Recording agent | Not before T + 60 minutes |
| 4. Erase Ana Demo (C2001) again on `/admin/privacy`, then `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh` | Owner | Right after this take is accepted, so "large print" does not reach a later `j1` or `j2` take. The erase also deletes Ana's voiceprint and consent; the reseed puts them back, which `j2` needs |

- The persona must hold no memory facts at the start (checked: a count from `fact_map`, never the text). A fact from an earlier take, or from a `j2` take that ran after the fence lifted, makes the spec refuse: chat 6 would not prove chat 4.
- So a retake costs an erase and an hour. Do steps 4 and then 3 again.
- `j2` also uses Ana Demo. Run `j2` inside the hour after step 1 (its memory writes are fenced) or after step 4.
- The take itself reads the balance only, so it needs no reseed before it. Every erase does need the reseed after it (step 1 and step 4).

## Owner steps

1. Before the take: erase and reseed as in step 1 above (or step 4 for a retake), as superuser, and tell the recording agent the time of the erase.
2. Keep the agent desk empty (nobody Ready) during the take, so the dispute stays in the queue.
3. After the take is accepted: erase Ana Demo again, then reseed (step 4).

## Prerequisites

- The live demo stack (`STACK_DEMO=1`) from main, with chat verification on (`SYNAPSE_CHAT_VERIFY=1` and `ESCALATION_HUMANS=1`, both in `deploy/compose.demo.yaml`) and the customer bundle built with the demo phone (`VITE_DEMO_PHONE=1`, the `STACK_DEMO=1` build).
- The memory extractor running: the agent log must not say `memory extraction off`. It needs `MEMORY_JOB_TOKEN_FILE` and the `memory.extract` role in `deploy/providers.toml`.
- Demo callers seeded: `.secrets/demo/seed-callers.env` holds Ana Demo (or set `DEMO_PERSONA` and `DEMO_CALLERS`).
- The supervisor login `demo-sup-1` in `secrets/demo-roster.md` (or `DEMO_ROSTER`). The spec uses it through the console API only, to learn chat 4's call id. No console page is filmed.
- `sqlite3` on the host, and read access to `results/stack/memory/memory.db` and `audit.jsonl` (or set `DEMO_STACK_DIR`). The spec opens the database read-only, as `e2e/lib/stack.mjs` does.
- The approved documents for opening hours (`guide-opening-hours-contact`) and the personal loan (`personal-loan`) in the knowledge base.
- Narration clips made first (`scripts/demo_narration.sh j9-everyday-requests`).

## What the take changes

| Change | Lasts | Clean up |
|---|---|---|
| Five chat records and their answer rows | For good | None |
| One chat queued for a person, then ended by the customer | For good (a call record) | None |
| Memory for Ana Demo: two transcripts, two episodes, one or more facts | 90 days for facts | Owner step 3: erase Ana Demo |
| Model calls: about 12 replies, one summary per verified chat, one extraction | | Book them in the demo spend ledger |

## If the memory step fails

The spec waits up to 5 minutes (`DEMO_JOB_WAIT_MS`) after chat 4 for a `fact_add` or `fact_update` row with chat 4's call id. It says which case it hit:

| Message | Meaning | Action |
|---|---|---|
| "still queued: the extractor is not running" | The job exists, nobody claims it | Check the agent log for `memory extraction off`; fix the token or the role |
| "no fact was written ... and no job is queued" | The transcript was not saved, the fence was up, or the model proposed no fact | Check the fence time, then the memory log. A chat that saves no transcript at close is a product defect: report it |
| "already holds this fact" | A `memory.dup` row: the fact was there before | Erase, wait an hour, retake |

## Demo data and masking

Synapse Bank and its customers are fictional. A "Demo data" tag is on screen for the whole video.

- Customer ID and date of birth go into the private field and show as dots. The chat shows "[customer ID withheld]" and "[date of birth withheld]".
- The demo phone's code is blurred the moment it is drawn, and the spec checks it is never echoed.
- The balance and the payments are sample bank data.
- The call id is read through the console API and never shown or logged. The memory audit card shows a count, never ids or text.

## Screen checks at 1280 by 720

- Both panels show side by side at 1280, so the line chooser (Call us panel) and the chat are on screen together. The chat uses the chosen line (`useCaller`: `start('chat', s.line)`).
- Sources and the status pill are zoomed (1.4 and 1.2) through a constructed style sheet; the page's CSP blocks a `<style>` tag.
- The two parts are separate browsers. Part one ends on a still card; the mux plays the parts in order, so the wait for the memory job is not in the video. Unverified live: that the mux drops part one's still tail (mpdecimate), as the j1 seats rely on.

## Rulings (owner, 2026-11-27)

- j9 stays one demo, dispute chapter included, so A9 is covered in full.
- Size: the commit that adds `j9-everyday-requests-demo.mp4` raises the cap to 6 MB for j9 only, in `scripts/check_demo_assets.py` and `tests/test_demo_assets_guard.py`. The cap is not changed before then.

## Chapters

Filled in after the take (first full frame of each chapter card).

| Time | Chapter |
|---|---|
| tbd | Opening hours |
| tbd | A loan rate |
| tbd | Dispute a charge |
| tbd | A balance |
| tbd | Between chats |
| tbd | The next chat remembers |

## Trimmed waits

The memory job runs between the two parts, off camera: about 30 to 90 seconds. The narration says so ("That wait is cut from this video"). The spec prints the real wait.

## Voices

Narrator only: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json). The chats are typed, so there is no call audio.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh j9-everyday-requests
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 1800; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j9-everyday-requests.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/j9-everyday-requests
node scripts/demo_narrated_mux.mjs $DEMO_OUT/j9-everyday-requests demos/j9-everyday-requests/j9-everyday-requests-demo.mp4 \
  --seat customer=$DEMO_OUT/j9-everyday-requests/customer.webm --seat customer2=$DEMO_OUT/j9-everyday-requests/customer2.webm
python3 scripts/check_demo_assets.py
```

At about 10 KB per second, 7 minutes lands near 4 MB. The MP4 commit raises the cap to 6 MB for j9 only (see Rulings).

## Dry run

None offline. The customer fixture (`npm run dev:customer`) plays one scripted lost-card chat: it starts one session, has no Sources, no other lines and no memory. Its selectors were checked against this spec's (line chooser, the radios, Message box, private field, Demo phone, status, End chat and its confirm, Start a new chat). The replies, Sources, the queue, the memory job and recall were not.

## Unverified until the first take

The whole live path, in particular: a chat on the balance line asking for verification by itself (`verify_caller` on the front door), the balance reply naming a figure, the front door handing the dispute to a person, a pure chat saving its transcript at close (the code path is the same as a call's, `save_call_memory`, but no test covers a chat), the extractor turning "large print" into a fact, recall reaching the specialist's instructions in time (fetched in the background within 5 seconds of verification), the reply naming it, and the MP4 size. The docs rule's outline approval step was skipped because this was prepared unattended.
