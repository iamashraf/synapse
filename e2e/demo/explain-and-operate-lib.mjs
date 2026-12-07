// Helpers of explain-and-operate, copied from removed demo files (git show 38a20bea9:e2e/demo/<file>): signInLangfuse from langfuse.mjs,
// sh, tidy and term from term.mjs, reviewIndex from the-observer-reads-the-call.spec.mjs. The audit chain helpers are new.
import { readFileSync, readdirSync, existsSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { LOOK } from './cards.mjs';

export async function signInLangfuse(l, expect, { base, user, passwordFile }) {
  await l.goto(`${base}/auth/sign-in`);
  await l.getByLabel('Email').fill(user);
  const pw = l.locator('input[type=password]');
  await expect(pw, 'the password field masks its value').toHaveAttribute('type', 'password');
  try {
    await pw.fill(readFileSync(passwordFile, 'utf8').trim());
    await l.getByRole('button', { name: /^Sign in$/ }).click();
    await expect.poll(() => new URL(l.url()).pathname.startsWith('/auth'), { message: 'signed in to Langfuse', timeout: 30000 }).toBe(false);
  } catch (e) {
    await pw.fill('').catch(() => {}); // a failure snapshot must not hold the value
    throw e;
  }
}

export const tidy = (text) => text.replace(/\x1b\[[0-9;]*m/g, '').replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4)).replaceAll(process.env.HOME ?? '\0', '~').trimEnd();

export function sh(cmd, { cwd, env = {} } = {}) {
  const r = spawnSync('bash', ['-c', cmd], { cwd, env: { ...process.env, ...env }, encoding: 'utf8', timeout: 120000, stdio: ['ignore', 'pipe', 'pipe'] });
  return { out: r.stdout ?? '', code: r.status ?? 1 };
}

export const term = (page, { cmd, out = '' }) => page.evaluate(([s, L]) => {
  document.getElementById('term')?.remove();
  const mk = (parent, css, text, id) => { const e = document.createElement('div'); e.style.cssText = css; if (text) e.textContent = text; if (id) e.id = id; parent.append(e); return e; };
  const root = mk(document.body, `position:fixed;inset:0;background:${L.bg};display:flex;align-items:center;justify-content:center;font-family:${L.font};`, '', 'term');
  const box = mk(root, `width:1120px;background:${L.surface};border:1px solid ${L.border};border-radius:12px;padding:24px 32px;`);
  mk(box, `color:${L.muted};font-size:15px;margin-bottom:22px;`, 'Real output of this take, run just before the recording');
  mk(box, `font:600 15px/1.4 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre-wrap;`, `$ ${s.cmd}`, 'term-cmd');
  if (s.out) mk(box, `font:14px/1.4 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre;margin-top:22px;max-height:330px;overflow:hidden;`, s.out, 'term-out');
}, [{ cmd, out }, LOOK]);

// The newest finished backup (scripts/backup.sh) taken after `after`: its copy of call-state's signed chain. Null when there is none.
export function chainFromBackup(root, after) {
  if (!existsSync(root)) return null;
  for (const stamp of readdirSync(root).filter((d) => /^\d{8}-\d{6}$/.test(d)).sort().reverse()) {
    const manifest = `${root}/${stamp}/manifest.json`;
    if (!existsSync(manifest) || Date.parse(JSON.parse(readFileSync(manifest, 'utf8')).taken_at) <= Date.parse(after)) continue;
    const vol = `${root}/${stamp}/callstate-audit`; // call-state writes <volume>/callstate; verifying the volume root would check no rows
    const dir = existsSync(`${vol}/callstate`) ? `${vol}/callstate` : vol;
    if (existsSync(dir)) return dir;
  }
  return null;
}

// The first row of this call in the chain: its segment file, line number (from 1) and decision.
export function rowOfCall(dir, callId) {
  for (const file of readdirSync(dir).filter((f) => /^audit-\d+\.jsonl$/.test(f)).sort()) {
    const lines = readFileSync(`${dir}/${file}`, 'utf8').split('\n');
    const i = lines.findIndex((l) => l.includes(callId) && JSON.parse(l).call_id === callId);
    if (i >= 0) return { file, line: i + 1, decision: JSON.parse(lines[i]).decision };
  }
  return null;
}

// Position of a call in the Quality list: flagged first, then newest (QualityListScreen order()).
export const reviewIndex = (reviews, id) => [...reviews].sort((a, b) => Number(b.verdict === 'flagged') - Number(a.verdict === 'flagged') || Date.parse(b.ended_at) - Date.parse(a.ended_at)).findIndex((r) => r.call_id === id);
