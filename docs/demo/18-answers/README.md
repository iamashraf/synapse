# Demo 18: the Answers page

A caller asks a question that the approved holiday-hours document answers. A supervisor then reads the answer: outcome, checks and the passages used. About 2 minutes, narrated.

Status: spec and narration written. Not yet recorded.

## What it shows

1. The Answers page.
2. The caller page: the question "What are your opening hours on public holidays?" and a reply that lists its sources.
3. The chat ended, then the new row in the Answers list (question, Grounded, gate score, citations, review state).
4. The answer detail: question, what the agent said, the four checks, the passages table with the cited one marked.
5. The notice that opening an answer is audited.

The video is one browser page that moves from the console to the caller page and back. The session cookie stays in the context.

## What it needs

- Demo 16 done: `demo-holiday-hours` approved, audience Everyone.
- Live stack up, the main line on a flow that reaches the General help specialist, model access.
- The demo supervisor in the roster.

## What it leaves behind

- One chat and 1 or 2 answer records (the second question runs only if the first reply has no sources). Opening the detail writes one audit row (`answer.read`).
- No settings or `flows/` change.

## How to run

```sh
scripts/demo_narration.sh 18-answers                # from the repo root: the clips (tts only)
cd e2e
DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/18-answers.spec.mjs
```

A take is 1 to 3 model calls. The agent's words vary, so the narration never quotes them. If the reply has no sources, the spec fails the take: run it again.

## How to record

From the repo root:

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/18-answers results/demo-out/18-answers/supervisor.webm docs/demo/18-answers/18-answers-demo.mp4
```

Check the size and the frames. The question and document are public text.

## Not checked offline

Whether the live agent answers from the document, and whether the front door routes this question to General help on the first message (the spec asks once more if not).
