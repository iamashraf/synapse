// Terminal demos (the EV set). Same pattern as prompt-promotion-gate (j8, owner-accepted 2026-11-27): every command runs OFF CAMERA first, then each
// narrated screen is a plain page that shows one real command and its real output. Not a live terminal. Nothing is typed on camera.
// A spec gives: its commands (cmds), a run(sh) that runs them and returns { key: { cmd?, out, code } }, and the chapters to narrate.
// Dry run: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 shows every screen as "(dry run: not run)" and runs no command.
// Commands run in DEMO_REPO (default: the checkout this spec is in) with DEMO_PY (default .venv/bin/python); a linked worktree needs both set.
import { existsSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { test, expect, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card, chapterCard, LOOK } from './cards.mjs';
import { pause } from './ui.mjs';

export { expect };
const HERE = new URL('../..', import.meta.url).pathname.replace(/\/$/, '');
export const REPO = process.env.DEMO_REPO ?? HERE;
export const PY = process.env.DEMO_PY ?? '.venv/bin/python';

// command output for the screen: no colour codes, hex ids cut, the home folder as ~
export const tidy = (text) => text.replace(/\x1b\[[0-9;]*m/g, '').replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4)).replaceAll(process.env.HOME ?? '\0', '~').trimEnd();
export const tail = (text, n) => text.split('\n').slice(-n).join('\n');
export const head = (text, n) => text.split('\n').slice(0, n).join('\n');
export const keep = (text, re) => text.split('\n').filter((l) => re.test(l)).join('\n');

// one command through bash in `cwd`: stdout (plus stderr when asked) and the exit code
export function sh(cmd, { cwd = REPO, timeout = 300000, withErr = false } = {}) {
  const r = spawnSync('bash', ['-c', cmd], { cwd, encoding: 'utf8', timeout, stdio: ['ignore', 'pipe', 'pipe'] });
  return { cmd, out: `${r.stdout ?? ''}${withErr ? r.stderr ?? '' : ''}`, code: r.status ?? 1 };
}

// refuses unless `gate` is a linked git worktree (never the main checkout) with the python venv linked in and a clean prompts/. Returns `at(cmd, opts)`: sh in that worktree
export function gateWorktree(gate) {
  if (!gate || !existsSync(`${gate}/${PY}`)) throw new Error('refused: set DEMO_GATE_REPO to a linked worktree of main with .venv linked in (README, Prerequisites)');
  const at = (cmd, o = {}) => sh(cmd, { cwd: gate, ...o });
  const gitDir = at('git rev-parse --absolute-git-dir').out.trim(), common = at('cd "$(git rev-parse --git-common-dir)" && pwd -P').out.trim();
  if (!gitDir || gitDir === common) throw new Error(`refused: ${gate} is the main checkout. Use a throwaway linked worktree (README)`);
  if (at('git status --short prompts/').out.trim()) throw new Error(`refused: prompts/ in ${gate} has local changes`);
  // the writes land where python imports synapse from (PROMPTS_ROOT is set from __file__): it must be this worktree's prompts/
  const root = at(`${PY} -c "from synapse.prompts.registry import PROMPTS_ROOT; print(PROMPTS_ROOT.resolve())"`, { timeout: 60000 }).out.trim();
  const want = at('cd prompts && pwd -P').out.trim();
  if (!root || root !== want) throw new Error(`refused: ${PY} in ${gate} imports synapse with PROMPTS_ROOT ${root || '(none)'}, not ${want}. Nothing was run`);
  return at;
}

// one terminal screen: the command, its output, an optional note. Plain page, console light look, element.style only
export const term = (page, { cmd, out = '', note = '' }) => page.evaluate(([s, L]) => {
  document.getElementById('term')?.remove();
  const mk = (parent, css, text, id) => { const e = document.createElement('div'); e.style.cssText = css; if (text) e.textContent = text; if (id) e.id = id; parent.append(e); return e; };
  const root = mk(document.body, `position:fixed;inset:0;background:${L.bg};display:flex;align-items:center;justify-content:center;font-family:${L.font};`, '', 'term');
  const box = mk(root, `width:1120px;background:${L.surface};border:1px solid ${L.border};border-radius:12px;box-shadow:0 8px 24px rgba(21,26,25,.16);padding:24px 32px;`);
  mk(box, `color:${L.muted};font-size:15px;margin-bottom:22px;`, 'Real output of this take, run just before the recording');
  mk(box, `font:600 15px/1.4 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre-wrap;`, `$ ${s.cmd}`, 'term-cmd');
  if (s.out) mk(box, `font:14px/1.4 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre;margin-top:22px;max-height:330px;overflow:hidden;`, s.out, 'term-out');
  if (s.note) mk(box, `color:${L.accent};font-size:17px;font-weight:600;margin-top:14px;`, s.note, 'term-note');
}, [{ cmd, out, note }, LOOK]);

/**
 * Defines the one test of a terminal demo.
 * cfg: id, name, credit (true when it spends model credit), confirm (true when it writes or runs something heavy), refuse (text for the refusal), cmds ({key: command text} for the dry run),
 *      run(sh) -> shots, intro { cold: [ids], title, subtitle }, chapters, end { subtitle, say: [ids] }.
 * chapter: { title, subtitle, screens: [{ shot, note?: string | (shots) => string, cues: [[lineId, 'cmd' | 'out' | 'note', holdMs]], shotName? }] }
 */
export function terminalDemo(cfg) {
  test(`${cfg.id} ${cfg.name}`, async ({ kase }) => {
    test.setTimeout(40 * 60 * 1000);
    const dry = fixtureRunOk(FIXTURES, CONSOLE);
    if (!dry && (cfg.credit || cfg.confirm) && (process.env.DEMO_CONFIRM !== '1' || (cfg.credit && process.env.DEMO_CREDIT_CONFIRM !== '1'))) {
      throw new Error(`refused: ${cfg.refuse} Set DEMO_CONFIRM=1${cfg.credit ? ' and DEMO_CREDIT_CONFIRM=1' : ''}.`);
    }
    const shots = dry ? Object.fromEntries(Object.entries(cfg.cmds).map(([k, cmd]) => [k, { cmd, out: '(dry run: not run)' }])) : await cfg.run(sh);
    for (const k of Object.keys(shots)) shots[k] = { ...shots[k], out: tidy(shots[k].out ?? '') };
    for (const ch of cfg.chapters) for (const sc of ch.screens) if (!shots[sc.shot]) throw new Error(`screen "${sc.shot}" has no shot: add it to cmds and to what run() returns`);
    writeFileSync(`${kase.dir}/outputs.json`, JSON.stringify(shots, null, 2)); // what the screens show, for the README and a review

    const lines = loadLines(cfg.id);
    const log = { marker: 0, cues: [] };
    const t = (await kase.open('operator')).page;
    const n = narrator(kase, lines, { page: t, seat: 'operator', dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
    try {
      await t.setContent('<!doctype html><title>Terminal</title><body style="margin:0"></body>');
      await t.bringToFront();
      await pause(t, 2000); // after a long cmds run the new window's first frames are not full size yet, so the black marker would read grey
      await n.marker();
      await test.step('open', async () => {
        if (cfg.intro.cold) await card(t, { title: cfg.intro.coldTitle, subtitle: cfg.intro.coldSubtitle }, { n, say: cfg.intro.cold });
        await card(t, { title: cfg.intro.title, subtitle: cfg.intro.subtitle }, { n, say: 'title' });
      });
      let num = 0;
      for (const ch of cfg.chapters) {
        await test.step(`${++num} ${ch.title}`, async () => {
          await chapterCard(t, n, { num, title: ch.title, subtitle: ch.subtitle }, { ms: 2400 });
          for (const s of ch.screens) {
            const note = typeof s.note === 'function' ? s.note(shots) : s.note;
            await term(t, { ...shots[s.shot], note: note ?? '' });
            for (const [id, part, hold] of s.cues) await n.point(id, t.locator(`#term-${part}`), { hold });
            if (s.shotName) await kase.shot(t, s.shotName);
          }
        });
      }
      await card(t, { title: cfg.intro.title, subtitle: cfg.end.subtitle }, { n, say: cfg.end.say, keep: true });
      await pause(t, 800);
    } finally {
      n.write();
    }
  });
}
