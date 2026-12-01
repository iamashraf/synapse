// Demo retrieval-eval (EV05): five retrieval variants compared on the tuning questions, then the chosen one scored once on the held-out questions
// against fixed thresholds. Narrated, one seat: `operator`, a terminal drawn as a plain page (e2e/demo/term.mjs, the prompt-promotion-gate pattern).
// Storyboard: demos/retrieval-eval/README.md. Free: no model call, only the local embedder (models/bge-small-en-v1.5). Writes nothing.
// `--split heldout` refuses a dirty working tree, so DEMO_REPO must be a clean checkout (a linked worktree with models/ linked in is fine).
// The narration names no outcome: the held-out read passes or misses, and the screen shows which (it missed two metrics on 2026-11-30).
// Run (headed, from e2e/): DEMO_REPO=... DEMO_PY=... npx playwright test -c demo/playwright.config.mjs --headed demo/retrieval-eval.spec.mjs
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174. Clips: scripts/demo_narration.sh retrieval-eval. UNVERIFIED until a live take.
import { terminalDemo, expect, PY, keep, head } from './term.mjs';

const CMD = {
  thresholds: `${PY} -c "from scripts.eval_retrieval import THRESHOLDS; [print(k, v) for k, v in THRESHOLDS.items()]"`,
  tuning: `${PY} scripts/eval_retrieval.py --split tuning`,
  heldout: `${PY} scripts/eval_retrieval.py --split heldout`,
};

terminalDemo({
  id: 'retrieval-eval',
  name: 'retrieval variants compared, then the held-out thresholds',
  confirm: true,
  refuse: 'this runs the held-out questions, which are read once per clean commit.',
  cmds: { ...CMD, held: CMD.heldout },
  run: (sh) => {
    expect(sh('git status --short').out.trim(), 'DEMO_REPO is a clean checkout (the held-out read refuses otherwise)').toBe('');
    const thresholds = sh(CMD.thresholds, { timeout: 60000 });
    expect(thresholds.out, 'five thresholds').toMatch(/recall_at_3 0\.85[\s\S]*false_answer_near_miss 0\.5/);
    const tuning = sh(CMD.tuning, { timeout: 600000 });
    expect(tuning.code, 'the tuning run succeeds').toBe(0);
    for (const v of ['keyword', 'vector', 'fused']) expect(tuning.out, `variant ${v} is listed`).toMatch(new RegExp(`^${v}\\s+\\d\\.\\d{3}`, 'm'));
    const held = sh(CMD.heldout, { timeout: 600000 });
    expect([0, 1], 'exit 0 all met, 1 a miss').toContain(held.code);
    const metrics = keep(held.out, /^ {2}"(recall_at_3|mrr|false_refusal|false_answer_near_miss|false_answer_out_of_scope)"|^missed:|^constants:/);
    expect(metrics, 'every metric is printed').toMatch(/recall_at_3[\s\S]*mrr[\s\S]*false_refusal[\s\S]*false_answer_near_miss[\s\S]*false_answer_out_of_scope/);
    return {
      thresholds,
      tuning: { ...tuning, out: head(tuning.out, 8) },
      held: { ...held, out: metrics },
    };
  },
  intro: { cold: ['cold-1', 'cold-2'], coldTitle: 'Retrieval is measured, not assumed', coldSubtitle: 'Held-out questions, fixed thresholds', title: 'Retrieval eval', subtitle: 'Each screen is a command and its real output' },
  chapters: [
    { title: 'The bar', subtitle: 'Thresholds fixed before the run', screens: [
      { shot: 'thresholds', cues: [['b-bar', 'out', 3000], ['b-floors', 'out', 2500]] },
    ] },
    { title: 'Five variants', subtitle: 'On the tuning questions', screens: [
      { shot: 'tuning', cues: [['t-run', 'cmd', 1200], ['t-table', 'out', 3500], ['t-pick', 'out', 3000]], shotName: '01-variants' },
    ] },
    { title: 'The held-out read', subtitle: 'The chosen variant, once', screens: [
      { shot: 'held', cues: [['h-run', 'cmd', 1200], ['h-metrics', 'out', 3500], ['h-verdict', 'out', 3500]], shotName: '02-heldout' },
    ] },
  ],
  end: { subtitle: 'What this does not show: answers judged by a model, or the console Answers page.', say: ['limits', 'next'] },
});
