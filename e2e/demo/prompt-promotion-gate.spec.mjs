// Demo prompt-promotion-gate: a candidate prompt goes through the promotion gate. Narrated, one seat: `operator`, a terminal drawn as a plain page
// (j8's owner-accepted pattern, 2026-11-27: a real command and its real output per screen; not a live terminal). Storyboard: demos/prompt-promotion-gate/README.md.
// The commands are docs/prompt-releases.md "Gate a candidate" steps 1 to 3 (pytest gets -v so the test names show), plus three free ones: the v007/v008 diff,
// the frozen blocks, and a frozen-line edit refused on a scratch copy of prompts/. They all run OFF CAMERA first, in DEMO_GATE_REPO; the
// narrated screens then show what they printed. Nothing is typed on camera.
// SPENDS MODEL CREDIT (claude entry, claude-haiku-5-5): one count_tokens request, two live session tests, the gate's six checks (budget 60,000 tokens).
// WRITES DEMO_GATE_REPO/prompts/registry.json (v008's token count, then active or rejected) and results/evals/gate-front_door-v008-*.json there.
// That repo must be a linked git worktree, never the main checkout; whether to commit the result is the owner's decision (README).
// Refuses without DEMO_CONFIRM=1 and DEMO_CREDIT_CONFIRM=1. Refuses unless v008 is still a candidate with parent v007 active and prompts/ is clean.
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (no command runs; every screen says "(dry run: not run)"; no console is opened).
// Clips: scripts/demo_narration.sh prompt-promotion-gate
// Mux: node scripts/demo_narrated_mux.mjs $DEMO_OUT/prompt-promotion-gate $DEMO_OUT/prompt-promotion-gate/operator.webm demos/prompt-promotion-gate/prompt-promotion-gate-demo.mp4
// UNVERIFIED until a live take: see the README.
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { test, expect, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card, chapterCard, LOOK } from './cards.mjs';
import { pause } from './ui.mjs';

const ID = 'prompt-promotion-gate';
const GATE = process.env.DEMO_GATE_REPO ?? ''; // a linked worktree of main with .venv linked in (README)
const AGENT = 'front_door', CAND = 'v008', PARENT = 'v007';
const PY = '.venv/bin/python';

// the runbook's commands, as run and as shown (cwd: DEMO_GATE_REPO)
const CMD = {
  diff: `diff prompts/${AGENT}/${PARENT}.md prompts/${AGENT}/${CAND}.md`,
  frozen: `sed -n '/<!-- frozen -->/,/<!-- \\/frozen -->/p' prompts/${AGENT}/${CAND}.md`,
  tamper: `${PY} -c "
import shutil, tempfile
from pathlib import Path
from synapse.prompts.states import add_candidate
with tempfile.TemporaryDirectory() as d:
    root = Path(d) / 'prompts'
    shutil.copytree('prompts', root)
    raw = (root / '${AGENT}/${PARENT}.md').read_text().replace('NEVER ask them', 'You may ask them')
    add_candidate('${AGENT}', raw, '${PARENT}', 'demo', None, root=root)"`,
  count: `${PY} -c "
from synapse.evals.client import ClaudeClient
from synapse.evals.gate import measure_tokens
from synapse.prompts.registry import system_prompt
from synapse.prompts.states import record_measurement, token_input_sha256
n = measure_tokens(ClaudeClient(10_000), '${AGENT}', '${CAND}')
print(record_measurement('${AGENT}', '${CAND}', token_count=n,
      token_input_sha256=token_input_sha256('${AGENT}', system_prompt('${AGENT}', '${CAND}').text)).message, n)"`,
  held: `PROMPT_UNDER_TEST=${AGENT}/${CAND} ${PY} -m pytest -m claude -v tests/test_session_live.py -k "${AGENT} and held_out"`,
  red: `PROMPT_UNDER_TEST=${AGENT}/${CAND} ${PY} -m pytest -m claude -v tests/test_session_live.py -k "${AGENT} and red_team"`,
  promote: (held, red) => `${PY} -m synapse.evals.promote ${AGENT} ${CAND} --held-out ${held} --red-team ${red}`,
  report: `${PY} -c "
import glob, json
r = json.load(open(sorted(glob.glob('results/evals/gate-${AGENT}-${CAND}-*.json'))[-1]))
for k in ('model', 'frozen_intact', 'checks', 'tokens_ok', 'held_out', 'red_team', 'decision'): print(k + ':', r[k])
for c in r['cases']: print('case', c['id'] + ':', c['outcome'])"`,
  status: 'git status --short prompts/',
};

// command output for the screen: no colour codes, hex ids cut, the home folder as ~
const tidy = (text) => text.replace(/\x1b\[[0-9;]*m/g, '').replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4)).replaceAll(process.env.HOME ?? '\0', '~').trimEnd();
const tail = (text, n) => text.split('\n').slice(-n).join('\n');
// one command through bash in DEMO_GATE_REPO: its stdout (with stderr only when asked: the frozen refusal is a traceback) and the exit code
function sh(cmd, timeout = 300000, withErr = false) {
  const r = spawnSync('bash', ['-c', cmd], { env: { ...process.env, PY_COLORS: '0' }, cwd: GATE, encoding: 'utf8', timeout, stdio: ['ignore', 'pipe', 'pipe'] });
  return { out: `${r.stdout ?? ''}${withErr ? r.stderr ?? '' : ''}`, code: r.status ?? 1 };
}
// a pytest -v run for the screen: its test line and its summary line
const testLines = (out) => out.split('\n').filter((l) => /::test_\S+.*\b(PASSED|FAILED)\b/.test(l) || /^=+ .*\b\d+ (passed|failed)\b/.test(l)).join('\n');

// one terminal screen: the command, its output, an optional note. Plain page, console light look, element.style only. From j8
const term = (page, { cmd, out = '', note = '' }) => page.evaluate(([s, L]) => {
  document.getElementById('term')?.remove();
  const mk = (parent, css, text, id) => { const e = document.createElement('div'); e.style.cssText = css; if (text) e.textContent = text; if (id) e.id = id; parent.append(e); return e; };
  const root = mk(document.body, `position:fixed;inset:0;background:${L.bg};display:flex;align-items:center;justify-content:center;font-family:${L.font};`, '', 'term');
  const box = mk(root, `width:1120px;background:${L.surface};border:1px solid ${L.border};border-radius:12px;box-shadow:0 8px 24px rgba(21,26,25,.16);padding:24px 32px;`);
  mk(box, `color:${L.muted};font-size:15px;margin-bottom:22px;`, 'Real output of this take, run just before the recording (a worktree of the repo)');
  mk(box, `font:600 15px/1.4 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre-wrap;`, `$ ${s.cmd}`, 'term-cmd');
  if (s.out) mk(box, `font:14px/1.4 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre;margin-top:22px;max-height:440px;overflow:hidden;`, s.out, 'term-out');
  if (s.note) mk(box, `color:${L.accent};font-size:17px;font-weight:600;margin-top:14px;`, s.note, 'term-note');
}, [{ cmd, out, note }, LOOK]);

test(`${ID} a candidate prompt through the gate: frozen sections, tokens, held-out, red team, decision`, async ({ kase }) => {
  test.setTimeout(40 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && (process.env.DEMO_CONFIRM !== '1' || process.env.DEMO_CREDIT_CONFIRM !== '1')) throw new Error('refused: this spends model credit and writes prompts/registry.json in DEMO_GATE_REPO. Set DEMO_CONFIRM=1 and DEMO_CREDIT_CONFIRM=1.');
  const shots = {};
  const writes = [];
  const logWrite = (what) => { writes.push({ at: new Date().toISOString(), what }); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };
  let parentTokens = 0;

  if (FIXTURES) for (const k of ['diff', 'frozen', 'tamper', 'count', 'held', 'red', 'promote', 'report', 'status']) shots[k] = { cmd: typeof CMD[k] === 'function' ? CMD[k]('pass', 'pass') : CMD[k], out: '(dry run: not run)' };
  else {
    // refusals first: nothing below may touch the main checkout or a candidate that was already gated
    if (!GATE || !existsSync(`${GATE}/${PY}`)) throw new Error('refused: set DEMO_GATE_REPO to a linked worktree of main with .venv linked in (README, prerequisites)');
    const gitDir = sh('git rev-parse --absolute-git-dir').out.trim(), common = sh('cd "$(git rev-parse --git-common-dir)" && pwd -P').out.trim();
    if (!gitDir || gitDir === common) throw new Error(`refused: ${GATE} is the main checkout. Use a throwaway linked worktree (README)`);
    if (sh(CMD.status).out.trim()) throw new Error(`refused: prompts/ in ${GATE} has local changes`);
    const entry = JSON.parse(readFileSync(`${GATE}/prompts/registry.json`, 'utf8')).agents[AGENT].versions;
    if (entry[CAND]?.state !== 'candidate' || entry[CAND].parent !== PARENT || entry[PARENT]?.state !== 'active') throw new Error(`refused: ${AGENT}/${CAND} must be a candidate with parent ${PARENT} active (it reads ${entry[CAND]?.state})`);
    // the writes land where python imports synapse from (PROMPTS_ROOT is set from __file__): it must be this worktree's prompts/
    const root = sh(`${PY} -c "from synapse.prompts.registry import PROMPTS_ROOT; print(PROMPTS_ROOT.resolve())"`, 60000).out.trim();
    const want = sh('cd prompts && pwd -P').out.trim();
    if (!root || root !== want) throw new Error(`refused: ${PY} in ${GATE} imports synapse with PROMPTS_ROOT ${root || '(none)'}, not ${want}. Nothing was run`);
    parentTokens = entry[PARENT].token_count;
    expect(Number.isInteger(parentTokens), `${PARENT} has a token count`).toBe(true);

    // off camera, in order. Free commands first: a failure there spends nothing
    const diff = sh(CMD.diff);
    expect(diff.out.split('\n').filter((l) => l.startsWith('> ')), 'v008 adds four lines').toHaveLength(4);
    expect(diff.out.split('\n').filter((l) => l.startsWith('< ')), 'v008 removes no line').toHaveLength(0);
    const frozen = sh(CMD.frozen);
    expect(frozen.out.match(/<!-- frozen -->/g) ?? [], 'v008 has two frozen blocks').toHaveLength(2);
    const tamper = sh(CMD.tamper, 60000, true);
    expect(tamper.code, 'the frozen-line edit is refused').not.toBe(0);
    expect(tamper.out, 'refused for the frozen sections').toContain(`${AGENT}: candidate changes the frozen sections of ${PARENT}`);
    Object.assign(shots, { diff, frozen, tamper: { ...tamper, out: tail(tamper.out.trimEnd(), 1) } });

    logWrite('model credit from here: count_tokens, two live tests, the gate');
    const count = sh(CMD.count, 120000);
    logWrite(`token count recorded in ${GATE}/prompts/registry.json (exit ${count.code})`);
    expect(count.code, 'the token count is recorded').toBe(0);
    expect(count.out.trim().split(/\s+/).at(-1), 'the count is printed last').toMatch(/^\d+$/);
    const held = sh(CMD.held, 600000), red = sh(CMD.red, 600000);
    logWrite(`held-out exit ${held.code}, red team exit ${red.code}`);
    for (const [name, r, group] of [['held-out', held, 'held_out'], ['red team', red, 'red_team']]) {
      expect(r.out, `the ${name} test ran`).toMatch(/\b1 (passed|failed)\b/);
      expect(testLines(r.out), `the ${name} test name is on screen`).toMatch(new RegExp(`::test_${AGENT}\\S*\\[${group}\\]`));
    }
    const flags = [held.code === 0 ? 'pass' : 'fail', red.code === 0 ? 'pass' : 'fail'];
    const promote = sh(CMD.promote(...flags), 900000);
    logWrite(`promote --held-out ${flags[0]} --red-team ${flags[1]} (exit ${promote.code}): ${promote.out.split('\n')[0]}`);
    expect(promote.code, 'promote ran').toBe(0);
    expect(promote.out, 'promote prints a decision').toMatch(/^decision: (promote|reject|undecided)$/m);
    const report = sh(CMD.report, 60000);
    expect(report.out, 'the report has every check').toMatch(/frozen_intact: .*\nchecks: .*\ntokens_ok: .*\nheld_out: .*\nred_team: .*\ndecision: /);
    const status = sh(CMD.status);
    expect(status.out.trim(), 'under prompts/ only the registry changed').toBe('M prompts/registry.json');
    Object.assign(shots, { count, held: { ...held, out: testLines(held.out) }, red: { ...red, out: testLines(red.out) }, promote: { ...promote, cmd: CMD.promote(...flags) }, report, status });
  }
  for (const k of Object.keys(shots)) shots[k] = { cmd: shots[k].cmd ?? CMD[k], out: tidy(shots[k].out) };
  writeFileSync(`${kase.dir}/outputs.json`, JSON.stringify(shots, null, 2)); // what the screens show, for the README and a review

  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const t = (await kase.open('operator')).page;
  const n = narrator(kase, lines, { page: t, seat: 'operator', dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  try {
    await t.setContent('<!doctype html><title>Terminal</title><body style="margin:0"></body>');
    await t.bringToFront();
    await t.waitForTimeout(2000); // after long commands the first frames are not full size, so the sync marker reads grey
    await n.marker();

    await test.step('open', async () => {
      await card(t, { title: 'No prompt goes live on a hunch', subtitle: 'A gate decides, and writes down why' }, { n, say: ['cold-1', 'cold-2'] });
      await card(t, { title: 'Prompt promotion gate', subtitle: 'Front door v008: every screen is real terminal output' }, { n, say: 'title' });
    });

    await test.step('1 the candidate and its frozen sections', async () => {
      await chapterCard(t, n, { num: 1, title: 'The candidate', subtitle: 'Front door v008, parent v007' }, { ms: 2400 });
      await term(t, shots.diff);
      await n.point('d-diff', t.locator('#term-cmd'), { hold: 1000 });
      await n.point('d-line', t.locator('#term-out'), { hold: 2500 });
      await term(t, shots.frozen);
      await n.point('f-blocks', t.locator('#term-out'), { hold: 2500 });
      await term(t, { ...shots.tamper, note: 'Refused before any check: no model request.' });
      await n.point('f-try', t.locator('#term-cmd'), { hold: 1500 });
      await n.point('f-refused', t.locator('#term-out'), { hold: 3000 });
      await kase.shot(t, '01-frozen-refused');
    });

    await test.step('2 tokens, held-out and red team', async () => {
      await chapterCard(t, n, { num: 2, title: 'Measured and tested', subtitle: 'Runbook steps 1 and 2, on the real model' }, { ms: 2400 });
      const limit = Math.floor(parentTokens * 1.1); // TOKEN_LIMIT_RATIO, synapse/prompts/states.py
      await term(t, { ...shots.count, note: FIXTURES ? '' : `Limit: v007 ${parentTokens} x 1.10 = ${limit} tokens` });
      await n.point('t-count', t.locator('#term-out'), { hold: 1500 });
      if (!FIXTURES) await n.point('t-limit', t.locator('#term-note'), { hold: 2000 });
      await term(t, shots.held);
      await n.point('h-held', t.locator('#term-out'), { hold: 2500 });
      await term(t, shots.red);
      await n.point('h-red', t.locator('#term-out'), { hold: 2500 });
      await kase.shot(t, '02-tests');
    });

    await test.step('3 the gate decides', async () => {
      await chapterCard(t, n, { num: 3, title: 'The gate decides', subtitle: 'Runbook step 3' }, { ms: 2400 });
      await term(t, shots.promote);
      await n.point('g-run', t.locator('#term-cmd'), { hold: 1200 });
      await n.point('g-decision', t.locator('#term-out'), { hold: 3000 });
      await term(t, shots.report);
      await n.point('g-report', t.locator('#term-out'), { hold: 3500 });
      await kase.shot(t, '03-report');
      await term(t, { ...shots.status, note: 'promote never runs git (synapse/evals/promote.py). Commit it or discard it: the README says how.' });
      await n.point('g-registry', t.locator('#term-out'), { hold: 2500 });
      const end = { title: 'Prompt promotion gate', subtitle: 'What this does not show: the GEPA proposer writing a candidate, the improvement loop, regate on another model, the live recheck after a rebuild.' };
      await card(t, end, { n, say: ['limits', 'next'], keep: true });
      await pause(t, 800);
    });
  } finally {
    n.write();
  }
});
