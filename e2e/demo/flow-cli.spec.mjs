// Demo flow-cli: narrated, one seat: `operator`, a terminal drawn as a plain page (the owner-accepted pattern of prompt-promotion-gate and j8: a real
// command and its real output per screen, run OFF CAMERA first; nothing is typed on camera). Storyboard: demos/flow-cli/README.md.
// The commands are `python -m synapse.flow` (validate, add, publish, bind, status, rollback, unbind, audit) on a throwaway flow `bd06_cli` and a
// test-only line `bd06_line`. They run in DEMO_CLI_REPO, a linked worktree of main with .venv linked in, NEVER the main checkout: the CLI writes the
// flows/ of the checkout it imports. Free: no model call, no stack, no container. Operator name on screen is `operator` (LOGNAME/USER are set for the commands).
// Refuses without DEMO_CONFIRM=1, unless DEMO_FIXTURES=1 (a dry run draws every screen with "(dry run: not run)" and runs nothing).
// Clips: scripts/demo_narration.sh flow-cli    Mux: node scripts/demo_narrated_mux.mjs $DEMO_OUT/flow-cli $DEMO_OUT/flow-cli/operator.webm demos/flow-cli/flow-cli-demo.mp4
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { test, expect, FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { LOOK } from './cards.mjs';
import { pause, clearPointer, demoTag } from './ui.mjs';
import { guardConfirm } from './bd-lib.mjs';

const ID = 'flow-cli';
const REPO = process.env.DEMO_CLI_REPO ?? ''; // a linked worktree of main with .venv linked in (README)
const PY = '.venv/bin/python', FLOW = 'bd06_cli', LINE = 'bd06_line';
const FILES = { v1: 'results/bd06_cli_v1.yaml', v2: 'results/bd06_cli_v2.yaml', broken: 'results/bd06_cli_broken.yaml' };

// the flow files: v1 has one AI step and an end; v2 sends the AI step's timeout to a person; the broken copy sends it to a step that does not exist
const V1 = `schema: 1
flow: ${FLOW}
description: Throwaway flow for the demo Flow command line.
start: help
steps:
  help:
    type: agent
    agent: general_help
    tools: [search_knowledge]
    max_turns: 200
    timeout_s: 1800
    on: {timeout: bye, max_turns: bye}
  bye: {type: end}
`;
const V2 = V1.replace('on: {timeout: bye, max_turns: bye}', 'on: {timeout: human, max_turns: bye}').replace('  bye: {type: end}', '  human: {type: escalate, queue: general}\n  bye: {type: end}');
const BROKEN = V1.replace('timeout: bye, max_turns: bye', 'timeout: nowhere, max_turns: bye');

// each screen: the command as shown (python for the venv's python) and the command as run
const CLI = 'python -m synapse.flow';
const SCREEN = {
  broken: [`${CLI} validate ${FILES.broken}`],
  fixed: [`${CLI} validate ${FILES.v1}`],
  add: [`${CLI} add ${FLOW} ${FILES.v1}`],
  publish: [`${CLI} publish ${FLOW} v001 --reason "first release"`],
  second: [`${CLI} add ${FLOW} ${FILES.v2}`, `${CLI} publish ${FLOW} v002 --reason "adds a person step"`],
  bind: [`${CLI} bind ${LINE} ${FLOW}@v002 --test-only --label "CLI test line"`],
  status: [`${CLI} status | grep -A2 '^${FLOW}'`, `${CLI} status | grep '^line ${LINE}'`],
  roll: [`${CLI} rollback ${FLOW} --reason "version 2 was wrong"`],
  'status-2': [`${CLI} status | grep -A2 '^${FLOW}'`, `${CLI} status | grep '^line ${LINE}'`],
  unbind: [`${CLI} unbind ${LINE}`],
  audit: [`${CLI} audit | tail -9`],
};
const NOTE = { broken: 'Exit code 1: refused.', fixed: 'Exit code 0: no problems.', audit: 'The head hash changes with every row.' };

// command output for the screen: no colour codes, long hex cut to dots plus the last 4, the home folder as ~
const tidy = (text) => text.replace(/\x1b\[[0-9;]*m/g, '').replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4)).replaceAll(process.env.HOME ?? '\0', '~').trimEnd();
// one command through bash in the worktree, as the user `operator`; returns stdout (stderr only when asked) and the exit code
function sh(cmd, withErr = false) {
  const r = spawnSync('bash', ['-c', cmd.replace(/(^|[\s|&;])python /g, `$1${PY} `)], { cwd: REPO, encoding: 'utf8', timeout: 120000, env: { ...process.env, LOGNAME: 'operator', USER: 'operator' } });
  return { out: `${r.stdout ?? ''}${withErr ? r.stderr ?? '' : ''}`, code: r.status ?? 1 };
}

// one terminal screen: the command(s), the output, an optional note. A plain page in the console's light look, element.style only
const term = (page, { cmd, out = '', note = '' }) => page.evaluate(([s, L]) => {
  document.getElementById('term')?.remove();
  const mk = (parent, css, text, id) => { const e = document.createElement('div'); e.style.cssText = css; if (text) e.textContent = text; if (id) e.id = id; parent.append(e); return e; };
  const root = mk(document.body, `position:fixed;inset:0;background:${L.bg};display:flex;align-items:center;justify-content:center;font-family:${L.font};`, '', 'term');
  const box = mk(root, `width:1120px;background:${L.surface};border:1px solid ${L.border};border-radius:12px;box-shadow:0 8px 24px rgba(21,26,25,.16);padding:24px 32px;`);
  mk(box, `color:${L.muted};font-size:15px;margin-bottom:22px;`, 'Real output of this take, run just before the recording (a throwaway worktree of the repo)');
  mk(box, `font:600 15px/1.4 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre-wrap;`, s.cmd.split('\n').map((l) => `$ ${l}`).join('\n'), 'term-cmd');
  if (s.out !== null) mk(box, `font:14px/1.4 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre;margin-top:22px;max-height:330px;overflow:hidden;`, s.out || '(no output)', 'term-out'); // null: the command is shown before it has run
  if (s.note) mk(box, `color:${L.accent};font-size:17px;font-weight:600;margin-top:14px;`, s.note, 'term-note');
}, [{ cmd, out, note }, LOOK]);

test(`${ID} validate, publish, bind and roll back a flow from a terminal`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  guardConfirm('this writes flows/ in DEMO_CLI_REPO (a throwaway worktree)');
  const shots = {}, writes = [];
  const logWrite = (what) => { writes.push({ at: new Date().toISOString(), what }); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };

  if (FIXTURES) for (const [k, cmds] of Object.entries(SCREEN)) shots[k] = { cmd: cmds.join('\n'), out: '(dry run: not run)' };
  else {
    // refusals first: nothing below may touch the main checkout, an earlier take's flow or a worktree that imports another synapse
    if (!REPO || !existsSync(`${REPO}/${PY}`)) throw new Error('refused: set DEMO_CLI_REPO to a linked worktree of main with .venv linked in (README, prerequisites)');
    const gitDir = sh('git rev-parse --absolute-git-dir').out.trim(), common = sh('cd "$(git rev-parse --git-common-dir)" && pwd -P').out.trim();
    if (!gitDir || gitDir === common) throw new Error(`refused: ${REPO} is the main checkout. Use a throwaway linked worktree (README)`);
    const root = sh(`${PY} -c "from synapse.flow.store import FLOWS_ROOT; print(FLOWS_ROOT.resolve())"`).out.trim();
    if (!root || root !== sh('cd flows && pwd -P').out.trim()) throw new Error(`refused: ${PY} in ${REPO} imports synapse with FLOWS_ROOT ${root || '(none)'}, not this worktree's flows/. Nothing was run`);
    if (existsSync(`${REPO}/flows/${FLOW}`)) throw new Error(`refused: ${REPO}/flows/${FLOW} exists, from an earlier take. Use a fresh worktree`);
    mkdirSync(`${REPO}/results`, { recursive: true });
    for (const [k, text] of [['v1', V1], ['v2', V2], ['broken', BROKEN]]) writeFileSync(`${REPO}/${FILES[k]}`, text);

    // off camera, in order. Every expectation is a claim a narration line makes
    const run = (k) => { const r = sh(SCREEN[k].join(' && '), k === 'broken'); logWrite(`${k}: exit ${r.code}`); shots[k] = { cmd: SCREEN[k].join('\n'), ...r }; return r; };
    let r = run('broken');
    expect(r.code, 'validate refuses the broken file').toBe(1);
    expect(r.out, 'it names the missing step').toMatch(/target_missing\s+help\s+event timeout goes to nowhere/);
    r = run('fixed'); expect([r.code, r.out.trim()], 'the fixed file passes silently').toEqual([0, '']);
    r = run('add'); expect([r.code, r.out], 'added as a candidate').toEqual([0, `flows: ${FLOW} v001 added as candidate\n`]);
    r = run('publish'); expect(r.out, 'published with its reason').toContain(`${FLOW} v001 candidate -> active (first release)`);
    r = run('second'); expect(r.out, 'v002 published').toContain(`${FLOW} v002 candidate -> active (adds a person step)`);
    r = run('bind'); expect(r.out.trim(), 'the line is bound').toBe(`${LINE} -> ${FLOW}@v002`);
    r = run('status'); expect(r.out, 'v002 active and the line on v002').toMatch(new RegExp(`${FLOW} active=v002[\\s\\S]*line ${LINE} -> ${FLOW}@v002 \\(test_only\\)`));
    r = run('roll'); expect(r.out, 'rolled back').toContain(`${FLOW} rollback v002 -> v001 (version 2 was wrong)`);
    r = run('status-2'); expect(r.out, 'v001 active and the line moved with it').toMatch(new RegExp(`${FLOW} active=v001[\\s\\S]*line ${LINE} -> ${FLOW}@v001 \\(test_only\\)`));
    r = run('unbind'); expect(r.out.trim()).toBe(`${LINE} unbound`);
    r = run('audit'); expect(r.out, 'the reasons are in the audit record').toMatch(/publish bd06_cli@v001 first release[\s\S]*rollback bd06_cli@v001 version 2 was wrong[\s\S]*\nhead [0-9a-f]{64}/);
    expect(r.out, 'the operator name on screen is `operator`').not.toContain(process.env.USER ?? '\0\0');
  }
  for (const k of Object.keys(shots)) shots[k] = { cmd: shots[k].cmd, out: tidy(shots[k].out), note: NOTE[k] ?? '' };
  writeFileSync(`${kase.dir}/outputs.json`, JSON.stringify(shots, null, 2)); // what the screens show, for the README and a review

  const t = (await kase.open('operator')).page;
  const n = narrator(kase, loadLines(ID), { page: t, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  const out = () => t.locator('#term-out'), cmd = () => t.locator('#term-cmd');
  try {
    await t.setContent('<!doctype html><title>Terminal</title><body style="margin:0"></body>');
    await demoTag(t);
    await t.bringToFront();
    await t.waitForTimeout(2000); // after long commands the first frames are not full size, so the sync marker reads grey
    await n.marker();

    await term(t, { ...shots.broken, out: null, note: '' });
    await n.point('title', cmd(), { hold: 800 });
    await n.point('b-cmd', cmd(), { hold: 600 });
    await term(t, shots.broken);
    await n.point('b-out', out(), { hold: 2200 });
    await term(t, shots.fixed);
    await n.point('f-ok', out(), { hold: 1800 });
    await term(t, shots.add);
    await n.point('add', out(), { hold: 1500 });
    await term(t, shots.publish);
    await n.point('publish', out(), { hold: 1800 });
    await term(t, shots.second);
    await n.point('second', out(), { hold: 2000 });
    await term(t, shots.bind);
    await n.point('bind', out(), { hold: 1500 });
    await term(t, shots.status);
    await n.point('status', out(), { hold: 2500 });
    await kase.shot(t, '01-status');
    await term(t, shots.roll);
    await n.point('roll', out(), { hold: 2000 });
    await term(t, shots['status-2']);
    await n.point('status-2', out(), { hold: 2500 });
    await term(t, shots.unbind);
    await n.point('unbind', out(), { hold: 1500 });
    await term(t, shots.audit);
    await n.point('audit', out(), { hold: 3000 });
    await kase.shot(t, '02-audit');
    await n.point('head', t.locator('#term-note'), { hold: 2000 }); // the note under the audit rows
    await n.point('close', cmd(), { hold: 1200 });
    await clearPointer(t);
    await pause(t, 600);
  } finally {
    n.write();
  }
});
