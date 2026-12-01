// Demo eval-gate-and-loop (EV01): judged knowledge answers, where a judge outage is never a pass, and the GEPA loop that writes a candidate prompt and never activates it.
// Narrated, one seat: `operator`, a terminal drawn as a plain page (e2e/demo/term.mjs). Storyboard: demos/eval-gate-and-loop/README.md.
// Commands, all run OFF CAMERA first in DEMO_GATE_REPO: `scripts/eval_gate.py --estimate` (free), `scripts/eval_gate.py --set tune --sample 8` (PAID, judged),
// three free pytest runs on fakes (judge outage, GEPA), then `python -m synapse.evals.gepa <agent> --live` (PAID, writes a candidate into prompts/).
// SPENDS MODEL CREDIT: the gate run is about 8 questions x 5 requests on the worker's model and the judge (sonnet); GEPA is capped by --budget-usd 2 (hard cap 20 in the code).
// WRITES DEMO_GATE_REPO/prompts/ (a candidate version and a registry entry) only if GEPA finds an improvement. DEMO_GATE_REPO must be a linked git worktree. Nothing is committed.
// Refuses without DEMO_CONFIRM=1 and DEMO_CREDIT_CONFIRM=1. Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (no command runs).
// If GEPA stops with "no failures" (the active prompt passes every check) or proposes nothing, the spec fails after the spend: README, Risks. UNVERIFIED until a live take.
import { terminalDemo, expect, PY, keep, tail, head, gateWorktree } from './term.mjs';

const GATE = process.env.DEMO_GATE_REPO ?? '';
const AGENT = process.env.DEMO_GEPA_AGENT ?? 'lost_card';
const RUN = `demo-ev01-${new Date().toISOString().slice(0, 10)}`;
const TESTS = (what) => `${PY} -m pytest -v ${what}`;
const OUTAGE = '-k "judge_down or judge_outage or total_outage or partial_judge_outage"';
const CMD = {
  estimate: `${PY} scripts/eval_gate.py --estimate`,
  gate: `${PY} scripts/eval_gate.py --set tune --sample 8`,
  outage: TESTS(`tests/test_eval_gate.py tests/test_eval_answers.py tests/test_eval_harness.py ${OUTAGE}`),
  gepaTests: TESTS('tests/test_gepa.py -k "never_activates or hard_cap or denylist or frozen_change"'),
  gepa: `${PY} -m synapse.evals.gepa ${AGENT} --budget-usd 2 --rounds 2 --run-id ${RUN} --live`,
  states: `${PY} -c "
import json
for k, v in json.load(open('prompts/registry.json'))['agents']['${AGENT}']['versions'].items(): print('${AGENT}', k, v['state'])"`,
  status: 'git status --short prompts/',
};
// a pytest -v run for the screen: its test lines and its summary line
const testLines = (out) => out.split('\n').filter((l) => /::test_\S+.*\b(PASSED|FAILED)\b/.test(l) || /^=+ .*\b\d+ (passed|failed)\b/.test(l)).map((l) => l.replace(/^tests\//, '')).join('\n');

terminalDemo({
  id: 'eval-gate-and-loop',
  name: 'judged answers, a judge outage is never a pass, and GEPA writes a candidate only',
  credit: true,
  refuse: 'this spends model credit (a judged gate run and a GEPA run) and may write a candidate prompt in DEMO_GATE_REPO.',
  cmds: CMD,
  run: (sh) => {
    const at = gateWorktree(GATE);
    const estimate = at(CMD.estimate, { timeout: 120000 });
    expect(estimate.out, 'the estimate names the judged run').toMatch(/^answers and judge\s+about [\d,]+ requests/m);
    const outage = at(CMD.outage, { timeout: 600000 });
    expect(outage.code, 'the outage tests pass').toBe(0);
    const gepaTests = at(CMD.gepaTests, { timeout: 600000 });
    expect(gepaTests.code, 'the GEPA tests pass').toBe(0);
    expect(testLines(gepaTests.out), 'the never-activates test is on screen').toContain('test_proposes_a_candidate_never_activates');
    const before = at(CMD.states);
    expect(before.out, `${AGENT} has an active version and no candidate before`).toMatch(/ active$/m);
    expect(before.out, 'no candidate yet').not.toMatch(/ candidate$/m);
    // PAID from here
    const gate = at(CMD.gate, { timeout: 1800000 });
    expect([0, 1, 2], `the gate exits with a verdict (3 is a crash)\n${gate.out.slice(-400)}`).toContain(gate.code);
    const gepa = at(CMD.gepa, { timeout: 3600000, withErr: true });
    expect(gepa.code, `gepa ran\n${gepa.out.slice(-400)}`).toBe(0);
    expect(gepa.out, 'gepa proposed a candidate (README, Risks: the active prompt may pass every check)').toMatch(/^proposed v\d+ \(candidate; gate and a person decide\)$/m);
    const states = at(CMD.states), status = at(CMD.status);
    expect(states.out, 'the candidate exists').toMatch(/ candidate$/m);
    expect(states.out.match(/ active$/gm), 'exactly one version is active, still the same one').toHaveLength(1);
    expect(status.out, 'only prompts/ changed').toMatch(/prompts\//);
    return {
      estimate: { ...estimate, out: head(estimate.out.trimEnd(), 3) },
      gate: { ...gate, out: tail(gate.out.trimEnd(), 14), code: gate.code },
      outage: { ...outage, out: testLines(outage.out) },
      gepaTests: { ...gepaTests, out: testLines(gepaTests.out) },
      gepa: { ...gepa, out: keep(gepa.out, /^(\S+: parent|proposed|no proposal)/) },
      states, status,
    };
  },
  intro: { cold: ['cold-1', 'cold-2'], coldTitle: 'A grade you can trust', coldSubtitle: 'An outage is never a pass', title: 'Eval gate and loop', subtitle: 'Each screen is a command and its real output' },
  chapters: [
    { title: 'The answer gate', subtitle: 'Questions, answers, a judge', screens: [
      { shot: 'estimate', cues: [['e-run', 'cmd', 1200], ['e-size', 'out', 3000]] },
      { shot: 'gate', note: (s) => `Exit ${s.gate.code}: 0 all targets met, 1 a target missed, 2 something ungraded`, cues: [['e-gate', 'cmd', 1500], ['e-result', 'out', 3500], ['e-exit', 'note', 3500]], shotName: '01-gate' },
    ] },
    { title: 'An outage is not a pass', subtitle: 'Tests with a judge that goes down', screens: [
      { shot: 'outage', cues: [['o-rule', 'cmd', 1500], ['o-tests', 'out', 4000]], shotName: '02-outage' },
    ] },
    { title: 'The improvement loop', subtitle: 'GEPA proposes. A person decides', screens: [
      { shot: 'gepaTests', cues: [['l-rule', 'out', 3500]] },
      { shot: 'gepa', cues: [['l-run', 'cmd', 1500], ['l-result', 'out', 3500]], shotName: '03-gepa' },
      { shot: 'states', cues: [['l-states', 'out', 4000]] },
      { shot: 'status', cues: [['l-files', 'out', 3000]] },
    ] },
  ],
  end: { subtitle: 'What this does not show: the held-out set, the gate for a prompt promotion, or the red team.', say: ['limits', 'next'] },
});
