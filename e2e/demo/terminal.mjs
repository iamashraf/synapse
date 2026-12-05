// Shared by the operator demos (PL07 to PL14): a terminal drawn as a plain page, one real command and its real output per screen
// (the prompt-promotion-gate pattern, owner-accepted 2026-11-27; not a live terminal). Every command runs OFF CAMERA first in DEMO_REPO,
// is checked, and the narrated screens then show what it printed. Nothing is typed on camera. Docs: demos/narration-kit.md
import { spawnSync } from 'node:child_process';
import { writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { card, LOOK } from './cards.mjs';
import { pause } from './ui.mjs';

// The checkout the commands run in: it needs .venv, .pki and .secrets (a worktree has none), so a worktree run sets DEMO_REPO to the main checkout.
export const REPO = process.env.DEMO_REPO ?? resolve(import.meta.dirname, '../..');
export const PY = '.venv/bin/python'; // shown as written; the command runs with cwd REPO

// output for the screen: no colour codes, long hex ids cut, the repo and home folders shortened
// eslint-disable-next-line no-control-regex
export const tidy = (text) => text.replace(/\x1b\[[0-9;]*m/g, '').replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4)).replaceAll(REPO, '.').replaceAll(process.env.HOME ?? '\0', '~').trimEnd();
// one command through bash in REPO: stdout (stderr too when asked) and the exit code
export function sh(cmd, { timeout = 120000, withErr = false, env = {} } = {}) {
  const r = spawnSync('bash', ['-c', cmd], { cwd: REPO, encoding: 'utf8', timeout, env: { ...process.env, ...env }, stdio: ['ignore', 'pipe', 'pipe'] });
  return { out: `${r.stdout ?? ''}${withErr ? r.stderr ?? '' : ''}`, code: r.status ?? 1 };
}

const term = (page, { cmd, out = '', note = '' }) => page.evaluate(([s, L]) => {
  document.getElementById('term')?.remove();
  const mk = (parent, css, text, id) => { const e = document.createElement('div'); e.style.cssText = css; if (text) e.textContent = text; if (id) e.id = id; parent.append(e); return e; };
  const root = mk(document.body, `position:fixed;inset:0;background:${L.bg};display:flex;align-items:center;justify-content:center;font-family:${L.font};`, '', 'term');
  const box = mk(root, `width:1120px;background:${L.surface};border:1px solid ${L.border};border-radius:12px;box-shadow:0 8px 24px rgba(21,26,25,.16);padding:24px 32px;`);
  mk(box, `color:${L.muted};font-size:15px;margin-bottom:22px;`, 'Real output of this take, run just before the recording');
  mk(box, `font:600 15px/1.4 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre-wrap;`, `$ ${s.cmd}`, 'term-cmd');
  if (s.out) mk(box, `font:14px/1.4 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre;margin-top:22px;max-height:330px;overflow:hidden;`, s.out, 'term-out');
  if (s.note) mk(box, `color:${L.accent};font-size:17px;font-weight:600;margin-top:14px;`, s.note, 'term-note');
}, [{ cmd, out, note }, LOOK]);

// screens: [{ cmd (shown), run (default cmd), env, timeout, withErr, check(r) (asserts the real result), show(out) (default: all), note,
//            beats: [[lineId, '#term-cmd' | '#term-out' | '#term-note', holdMs]] }]
// open / close: { title, subtitle, say: [lineIds] }. Writes outputs.json (what the screens show) and cues.json.
export async function filmOperator(kase, id, { open, close, screens }) {
  const shots = [];
  for (const s of screens) {
    if (FIXTURES) { shots.push({ cmd: s.cmd, out: '(dry run: not run)' }); continue; }
    const r = sh(s.run ?? s.cmd, s);
    s.check?.(r);
    shots.push({ cmd: s.cmd, out: tidy(s.show ? s.show(r.out) : r.out) });
  }
  writeFileSync(`${kase.dir}/outputs.json`, JSON.stringify(shots, null, 2));
  const t = (await kase.open('operator')).page;
  const n = narrator(kase, loadLines(id), { page: t, seat: 'operator', dir: kase.dir, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  try {
    await t.setContent('<!doctype html><title>Terminal</title><body style="margin:0"></body>');
    await t.bringToFront();
    await pause(t, 2000); // after long commands the first frames are not full size, so the sync marker reads grey
    await n.marker();
    await card(t, { title: open.title, subtitle: open.subtitle, tag: 'Demo data' }, { n, say: open.say });
    for (const [i, s] of screens.entries()) {
      await term(t, { ...shots[i], note: s.note ?? '' });
      for (const [line, target, hold = 2000] of s.beats) await n.point(line, t.locator(target), { hold });
      await kase.shot(t, `${String(i + 1).padStart(2, '0')}-screen`);
    }
    await card(t, { title: close.title, subtitle: close.subtitle, tag: 'Demo data' }, { n, say: close.say, keep: true });
    await pause(t, 800);
  } finally {
    n.write();
  }
}
