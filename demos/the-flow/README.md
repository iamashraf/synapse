# The Flow

Demo 2 of 3 (Foundations, The Flow, The Call). A flow is a fixed map that decides which agent handles each step of a call. The demo has the Builder chat draft a small flow (two agents, a way to a person, an end), reads it as a map, adds one connection by hand, releases it (submit, gate, test, live) and puts it on a phone line. The call itself is the next demo. About 9 minutes.

## Chapters

| Time | Chapter |
|------|---------|
| 0:00 | The flow |
| 0:48 | What exists |
| 1:15 | Describe it in the Builder chat |
| 2:03 | The map |
| 2:27 | Step settings and connections |
| 4:46 | One hand edit |
| 5:26 | Release |
| 6:53 | Put it on a line |
| 8:17 | The record |

## What it shows

- The assistant's answer is only a proposal. Nothing is stored until Save as draft.
- The map has steps (agent, person, end) and connections. An agent can only hand off along a connection that exists. Every agent step has a way out on turn limit and timeout.
- The chat draft leaves the second agent without a way to a person. One connection added by hand fixes it. The header shows "No problems" and each save is a new draft revision.
- For a flow the gate runs three rule checks (valid against the current studio set, every connection walked, locked versions current). No model is involved. Test and live follow, and going live asks for the password again.
- A line is released the same way. Its gate has two checks (valid against the current studio set, and locks). The audit log shows the person for both promotions.

## Make it

See [GUIDE.md](GUIDE.md) for the steps by hand, the one-time prep of the two specialists and the recording commands.

- Take suffix: `_ta` (letters only, ids are never free again). Rehearsal used `_tb` (a live flow and a live line, number `+15550100194`).
- Ids: flow `flw_rates_hours_ta`, line `rates_hours_line_ta`, number `+15550100193`.
- The video is not committed. Review it from `results/review/the-flow/`.
