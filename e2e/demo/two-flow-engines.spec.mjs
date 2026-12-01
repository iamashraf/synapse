// Demo two-flow-engines (EV06): the same five scripted calls on the `direct` and the `langgraph` flow engine, and the parity report that compares them.
// Narrated, one seat: `operator`, a terminal drawn as a plain page (e2e/demo/term.mjs). Storyboard: demos/two-flow-engines/README.md.
// The two PAID passes are OWNER STEPS before this spec (README): `node e2e/parity-live.mjs --engine direct --live`, then recreate `agent` with
// FLOW_ENGINE=langgraph, then `--engine langgraph --live` (about 2 USD for both, live Claude requests; the second pass touches the stack, so it is not the spec's to do).
// This spec only reads results/parity/{direct,langgraph}.json and runs free commands: the offline parity tests and `parity-live.mjs --report`.
// It refuses unless both files exist, are live runs (not a dry run's fake driver) and are labelled with their engine.
// WRITES results/parity/report-<time>.md in DEMO_REPO (untracked). Run (headed, from e2e/): DEMO_REPO=... npx playwright test -c demo/playwright.config.mjs --headed demo/two-flow-engines.spec.mjs
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174. Clips: scripts/demo_narration.sh two-flow-engines. UNVERIFIED until a live take.
import { existsSync, readFileSync } from 'node:fs';
import { terminalDemo, expect, PY, REPO, tail, keep } from './term.mjs';

const CMD = {
  tests: `${PY} -m pytest -q tests/test_flow_engine_parity.py tests/test_flow_engine_conformance.py tests/test_flow_engine_langgraph.py`,
  calls: `node -e "
const r = (f) => JSON.parse(require('fs').readFileSync('results/parity/' + f + '.json')).calls;
const [d, l] = [r('direct'), r('langgraph')];
for (const n of Object.keys(d)) console.log(n.padEnd(16), 'flow steps', d[n].flow.length, 'vs', l[n]?.flow.length, ' tool calls', JSON.stringify(d[n].tools) === JSON.stringify(l[n]?.tools) ? 'same' : 'DIFFERENT')"`,
  report: 'node e2e/parity-live.mjs --report results/parity/direct.json results/parity/langgraph.json',
};

terminalDemo({
  id: 'two-flow-engines',
  name: 'the same calls on the direct and langgraph engines, parity checked',
  confirm: true,
  refuse: 'this writes a parity report file in DEMO_REPO (the paid passes are owner steps).',
  cmds: CMD,
  run: (sh) => {
    for (const engine of ['direct', 'langgraph']) {
      const file = `${REPO}/results/parity/${engine}.json`;
      if (!existsSync(file)) throw new Error(`refused: ${file} is missing. Run the live pass for ${engine} first (README, Owner steps). Nothing was run.`);
      const j = JSON.parse(readFileSync(file, 'utf8'));
      if (j.engine !== engine || j.live !== true || j.aborted) throw new Error(`refused: ${file} must be a complete live ${engine} run (engine ${j.engine}, live ${j.live}, aborted ${j.aborted}).`);
    }
    const tests = sh(CMD.tests, { timeout: 600000 });
    expect(tests.code, 'the offline parity tests pass').toBe(0);
    expect(tests.out, 'a pytest summary').toMatch(/\d+ passed/);
    const calls = sh(CMD.calls, { timeout: 60000 });
    expect(calls.out.trim().split('\n'), 'five scenarios').toHaveLength(5);
    const report = sh(CMD.report, { timeout: 60000 });
    expect([0, 1], 'exit 0 pass, 1 mismatch (2 is a setup error or inconclusive)').toContain(report.code);
    expect(report.out, 'the report names its overall result').toMatch(/Overall: \*\*(pass|fail)\*\*/);
    return { tests: { ...tests, out: tail(tests.out.trimEnd(), 2) }, calls, report: { ...report, out: keep(report.out, /^(Overall|\| (content|verified-tool|handoff|freeze-yes-back|freeze-no) |Reply delay|saved)/) } };
  },
  intro: { cold: ['cold-1', 'cold-2'], coldTitle: 'Two engines, one behaviour', coldSubtitle: 'Parity is checked, not assumed', title: 'Two flow engines', subtitle: 'Each screen is a command and its real output' },
  chapters: [
    { title: 'Offline first', subtitle: 'The engines agree on every scripted path', screens: [
      { shot: 'tests', cues: [['o-run', 'cmd', 1200], ['o-pass', 'out', 3000]], shotName: '01-offline' },
    ] },
    { title: 'The same five calls', subtitle: 'Run live, once on each engine', screens: [
      { shot: 'calls', cues: [['c-five', 'out', 3500], ['c-same', 'out', 3000]], shotName: '02-calls' },
    ] },
    { title: 'The parity report', subtitle: 'Steps, tool calls and delay', screens: [
      { shot: 'report', cues: [['r-run', 'cmd', 1200], ['r-overall', 'out', 3500], ['r-delay', 'out', 3000]], shotName: '03-report' },
    ] },
  ],
  end: { subtitle: 'What this does not show: switching the engine on the stack, or a caller cutting in mid-sentence.', say: ['limits', 'next'] },
});
