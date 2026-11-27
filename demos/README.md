# Synapse demos

Each demo is one narrated story on a live local stack, from the customer's first message to the record a supervisor checks. This is the planned set. The old per-feature demos were folded into these stories; they stay in git history.

## The set

| Id | Demo | For | Length | Status |
|---|---|---|---|---|
| `h0` | Synapse in 90 seconds | Everyone | 90 s | Planned (cut from j1 to j4) |
| `j1` | [Lost card in chat](j1-lost-card-chat/README.md) | Skimmer, buyer, risk | 4 min | Recorded and approved |
| `j2` | [Lost card by phone](j2-lost-card-call/README.md) | Buyer, operations | 3.3 min | Recorded (voice auth, 3:17), approved |
| `j3` | [A person takes over](j3-person-takes-over/README.md) (the agent desk) | Human agent, operations | 4 min | Spec and narration ready; recording pending |
| `j4` | [A supervisor's shift](j4-supervisor-shift/README.md) | Supervisor, operations | 5 min | Spec and narration ready; recording pending |
| `j5` | [Answers from approved documents](j5-answers-from-documents/README.md) | Risk, admin | 3.5 min | Spec and narration ready; recording pending |
| `j6` | [What the AI may do, and the record](j6-ai-limits-and-record/README.md) | Compliance, risk, security | 4.5 min | Spec and narration ready; recording pending |
| `j7` | [Build and publish a flow](j7-build-and-publish-a-flow/README.md) | Admin | 6 min | Spec and narration ready, fixture dry run only; recording pending (needs the redeployed console) |
| `j8` | Run it and trace one call | Developer | 3 min | Deferred |

## Watch

Open `demos/<id>/<id>-demo.mp4`, for example [j1-lost-card-chat-demo.mp4](j1-lost-card-chat/j1-lost-card-chat-demo.mp4). Each folder README lists the chapters and times.

Narration is AI-generated with Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2).

## Honesty rules

- Demos use fictional personas and sample data. No credentials, codes, tokens or real caller data.
- Each README has a "What it does not show" section, and says "unverified" where a fact was not checked live.

## What gets committed

- One MP4 per demo folder, named `<folder>-demo.mp4`, at most 4 MB. Plus the README, `narration.json` and up to 6 small screenshots (under 300 KB each).
- Raw recordings and audio stay out of git (`results/demo-out` or `$DEMO_OUT`). `python3 scripts/check_demo_assets.py` and `tests/test_demo_assets_guard.py` enforce this.
- Specs in `e2e/demo/` reproduce the demos. Specs marked "Source material" belong to removed folders and feed later journeys.

## Tooling

- Reseed the demo callers before each take: [reseed-demo-callers.md](reseed-demo-callers.md).
- Voice capture: [capture-notes.md](capture-notes.md). Narration: [narration-kit.md](narration-kit.md) and [narration-voice.md](narration-voice.md).
- Encode with `scripts/demo_encode.sh`, join with `scripts/demo_join.sh`, shots with `scripts/demo_publish_shots.py`, mux with `scripts/demo_mux.sh` (tests: `node --test e2e/tests/demo-mux.test.mjs`).
