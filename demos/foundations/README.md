# Foundations

Demo 1 of 3 (Foundations, The Flow, The Call). It opens on a multi-agent system built on LangGraph and shows its parts as versioned objects: a tool, a guardrail, a policy, a document and a specialist agent. Each one is saved as a draft, tested, published as a version, put through the gate, then promoted to test and live. About 9 minutes.

## Chapters

| Time | Chapter |
|------|---------|
| 0:00 | Opening and map |
| 0:54 | An MCP server and a tool |
| 3:17 | Guardrail and policy |
| 4:49 | Knowledge |
| 5:25 | A specialist agent |
| 8:41 | The rest, from the record |
| 9:06 | Who changed what |

## What it shows

- The agent first gets a test scenario with a wrong expectation. The gate fails, the trials show the judge's reasons, and nothing goes live. After the fix the gate passes and the agent goes live at v2.
- Tools, guardrails and policies use code checks only at the gate. Only the agent runs a model eval (three trials).
- A specialist with no scenario passes the gate on code checks only. Model evals then shows "Not run". This is not shown in the video.
- A policy can only narrow what is allowed. There is no refusal to show, so the demo says only that.

## Make it

See [GUIDE.md](GUIDE.md) for the steps by hand and the recording commands. Chapter 6 needs the extra tools and agents built once with `DEMO_PRESEED=1`.

- Take suffix: `_l` (letters only, ids are never free again). Rehearsals used `_a` to `_k`.
- Extras: `fnd_hours`, `fnd_loan`, `fnd_hours_helper`, `fnd_loan_helper`.
- The video is not committed. Review it from `results/review/foundations/`.
