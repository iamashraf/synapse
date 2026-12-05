// Shared by the operator terminal demos (PL15 to PL18, PL20, PL21): j8's pattern, a terminal drawn as a plain page. Each screen is one real command and its real output,
// run OFF CAMERA first (sh), then shown. Nothing is typed on camera, and the screens carry no card or title: the narration runs from the first frame.
// DEMO_REPO: the checkout whose stack and files the commands read (default: this checkout). From a worktree, point it at the main checkout (results/stack, .secrets live there).
// DEMO_FIXTURES=1: dry run, no command runs, every screen says "(dry run: not run)".
import { spawnSync } from 'node:child_process';
import { resolve } from 'node:path';
import { FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { LOOK } from './cards.mjs';

export { FIXTURES };
export const REPO = process.env.DEMO_REPO ?? resolve(import.meta.dirname, '../..');
export const PY = process.env.DEMO_PY ?? `${REPO}/.venv/bin/python`;

// no colour codes, long hex ids cut, the home folder as ~
export const tidy = (text) => text.replace(/\x1b\[[0-9;]*m/g, '').replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4)).replaceAll(process.env.HOME ?? '\0', '~').trimEnd();

// one command through bash in REPO: stdout (stderr too when asked) and the exit code. A dry run returns the placeholder and runs nothing
export function sh(cmd, { timeout = 120000, withErr = false, env = {}, show = cmd } = {}) {
  if (FIXTURES) return { cmd: show, out: '(dry run: not run)', code: 0 };
  const r = spawnSync('bash', ['-c', cmd], { cwd: REPO, encoding: 'utf8', timeout, env: { ...process.env, ...env }, stdio: ['ignore', 'pipe', 'pipe'] });
  return { cmd: show, out: `${r.stdout ?? ''}${withErr ? r.stderr ?? '' : ''}`, code: r.status ?? 1 };
}

export const need = (ok, why) => { if (!FIXTURES && !ok) throw new Error(`refused: ${why}`); };
export const needEnv = (...names) => { for (const k of names) need(process.env[k] === '1', `set ${k}=1 (see the README: what this run reads and changes)`); };
// a screen must never show a value: the values come from a file at run time, never from the spec
export const needNone = (out, values, what) => { for (const v of values) if (v.length >= 4 && new RegExp(`(^|[^A-Za-z0-9])${v.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}([^A-Za-z0-9]|$)`).test(out)) throw new Error(`refused: ${what} would show a secret value; nothing was recorded`); };

// one terminal screen: the command, its output, an optional note (j8)
export const term = (page, { cmd, out = '', note = '', maxH = 330 }) => page.evaluate(([s, L]) => {
  document.getElementById('term')?.remove();
  const mk = (parent, css, text, id) => { const e = document.createElement('div'); e.style.cssText = css; if (text) e.textContent = text; if (id) e.id = id; parent.append(e); return e; };
  const root = mk(document.body, `position:fixed;inset:0;background:${L.bg};display:flex;align-items:center;justify-content:center;font-family:${L.font};`, '', 'term');
  const box = mk(root, `width:1120px;background:${L.surface};border:1px solid ${L.border};border-radius:12px;box-shadow:0 8px 24px rgba(21,26,25,.16);padding:24px 32px;`);
  mk(box, `color:${L.muted};font-size:15px;margin-bottom:22px;`, 'Real output of this take, run just before the recording');
  mk(box, `font:600 15px/1.4 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre-wrap;`, `$ ${s.cmd}`, 'term-cmd');
  if (s.out) mk(box, `font:14px/1.4 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre;margin-top:22px;max-height:${s.maxH}px;overflow:hidden;`, s.out, 'term-out');
  if (s.note) mk(box, `color:${L.accent};font-size:17px;font-weight:600;margin-top:14px;`, s.note, 'term-note');
}, [{ cmd, out, note, maxH }, LOOK]);

// beats: [{ shot: { cmd, out, note?, maxH? }, say: [[lineId, 'cmd' | 'out' | 'note', holdMs?], ...], snap?: name }]
// Every line of demos/<id>/narration.json must be said exactly once, and no beat may name an unknown line: checked before the browser opens.
export async function play(kase, id, beats) {
  const lines = loadLines(id);
  const said = beats.flatMap((b) => b.say.map(([l]) => l));
  const known = new Set(lines.map((l) => l.id));
  const bad = said.filter((l) => !known.has(l)), dupe = said.filter((l, i) => said.indexOf(l) !== i), unused = [...known].filter((l) => !said.includes(l));
  if (bad.length || dupe.length || unused.length) throw new Error(`narration.json and the beats disagree: unknown ${bad}, twice ${dupe}, never said ${unused}`);
  const t = (await kase.open('operator')).page;
  const n = narrator(kase, lines, { page: t, dir: kase.dir, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  try {
    await t.setContent('<!doctype html><title>Terminal</title><body style="margin:0"></body>');
    await t.bringToFront();
    await term(t, beats[0].shot);
    await t.waitForTimeout(2000); // after long commands the new window's first frames are not full size, so the sync marker reads grey
    await n.marker();
    for (const b of beats) {
      await term(t, b.shot);
      for (const [lineId, which, hold = 1500] of b.say) await n.point(lineId, t.locator(`#term-${which}`), { hold });
      if (b.snap) await kase.shot(t, b.snap);
    }
  } finally {
    n.write(); // $DEMO_OUT/<id>/cues.json
  }
}
