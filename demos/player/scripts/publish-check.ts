// Pre-publish scan: text that must not reach a public site. Findings name file, line and rule, never the match.
import { execFileSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';

export interface Finding { file: string; line: number; rule: string }

const RULES: [string, RegExp][] = [
  ['private key', /-----BEGIN [A-Z ]*PRIVATE KEY-----/],
  ['AWS access key', /\bAKIA[0-9A-Z]{16}\b/],
  ['GitHub token', /\bgh[pousr]_[A-Za-z0-9]{30,}\b/],
  ['API key (sk-)', /\bsk-[A-Za-z0-9_-]{20,}/],
  ['Slack token', /\bxox[abprs]-[A-Za-z0-9-]{10,}/],
  ['JWT', /\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\./],
  ['secret assignment', /\b(?:password|passwd|secret|api[_-]?key|token)\s*[:=]\s*["']?[A-Za-z0-9+/_-]{12,}/i],
  ['absolute /Users/ path', /\/Users\/[A-Za-z0-9._-]+/],
  ['absolute /home/ path', /(?<![\w.])\/home\/[A-Za-z0-9._-]+\//],
];

const EMAIL = /[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})/g;
// Reserved or non-routable domains cannot receive mail, so they are not real-looking (the local Langfuse login is admin@synapse.local).
const SAFE_EMAIL_DOMAIN = /(?:^|\.)(?:example\.(?:com|org|net)|test|invalid|localhost|example|local)$/i;

const URL_HOST = /\b[a-z][a-z0-9+.-]*:\/\/(?:[^@\s/]*@)?(\[[0-9a-f:]+\]|[^/\s:?#)\]>"'`|]+)/gi;
/** A host is internal if it is a private address, has no dot, or ends in a private-use name. */
export function internalHost(host: string): boolean {
  const h = host.toLowerCase();
  if (h === 'localhost' || h === '127.0.0.1' || h.endsWith('.localhost')) return false; // the documented local names
  if (/^(?:10|127)\.\d+\.\d+\.\d+$/.test(h) || h.startsWith('192.168.') || /^172\.(?:1[6-9]|2\d|3[01])\./.test(h) || h.startsWith('169.254.') || h === '0.0.0.0') return true;
  if (h.startsWith('[')) return h !== '[::1]';
  if (!h.includes('.')) return true;
  return /\.(?:internal|local|lan|corp|home|intranet|private|svc|cluster\.local)$/.test(h);
}

function escapeRe(s: string): string { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }

export function scanText(file: string, text: string, secrets: string[] = []): Finding[] {
  const out: Finding[] = [];
  const secretRes = secrets.map((v) => new RegExp(`(?<![A-Za-z0-9])${escapeRe(v)}(?![A-Za-z0-9])`));
  text.split('\n').forEach((l, i) => {
    const line = i + 1;
    for (const [rule, re] of RULES) if (re.test(l)) out.push({ file, line, rule });
    for (const m of l.matchAll(EMAIL)) if (!SAFE_EMAIL_DOMAIN.test(m[1] ?? '')) out.push({ file, line, rule: 'email address' });
    for (const m of l.matchAll(URL_HOST)) if (internalHost(m[1] ?? '')) out.push({ file, line, rule: 'internal hostname' });
    if (secretRes.some((re) => re.test(l))) out.push({ file, line, rule: 'seed credential or secret value' });
  });
  return out;
}

/** Repo roots to look for secret files in: this checkout and, from a git worktree, the main checkout. */
export function repoRoots(from: string): string[] {
  const roots = [resolve(from)];
  try {
    const common = execFileSync('git', ['rev-parse', '--path-format=absolute', '--git-common-dir'], { cwd: from, encoding: 'utf8' }).trim();
    roots.push(dirname(common));
  } catch { /* not a git checkout: the patterns still run */ }
  return [...new Set(roots)];
}

/**
 * Secret values from the local secret files, if present: the roster's password and invite columns,
 * the seed callers' PINs, birth dates and card digits, and any one-line file under .secrets/.
 */
export function loadSecrets(roots: string[]): string[] {
  const out = new Set<string>();
  for (const root of roots) {
    const roster = join(root, 'secrets/demo-roster.md');
    if (existsSync(roster)) {
      let cols: number[] = [];
      for (const l of readFileSync(roster, 'utf8').split('\n')) {
        if (!l.trim().startsWith('|')) { cols = []; continue; }
        const cells = l.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
        if (/^[-: ]+$/.test(cells.join(''))) continue;
        if (cells.some((c) => /password|invite|token|secret/i.test(c))) { cols = cells.flatMap((c, i) => (/password|invite|token|secret/i.test(c) ? [i] : [])); continue; }
        for (const i of cols) { const v = cells[i]?.replace(/`/g, ''); if (v && v.length >= 6) out.add(v); }
      }
    }
    const seed = join(root, '.secrets/demo/seed-callers.env');
    if (existsSync(seed)) {
      for (const l of readFileSync(seed, 'utf8').split('\n')) {
        const [kind, , value] = l.split('\t');
        if (kind && value && /^(?:pin|dob|card-last4)$/.test(kind)) out.add(value.trim());
      }
    }
    const dir = join(root, '.secrets');
    if (existsSync(dir)) for (const f of walk(dir)) {
      if (statSync(f).size > 4096) continue;
      const v = readFileSync(f, 'utf8').trim();
      if (v.length >= 12 && !/\s/.test(v)) out.add(v);
    }
  }
  return [...out];
}

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = join(dir, e.name);
    return e.isDirectory() ? walk(p) : e.isFile() ? [p] : [];
  });
}

export function report(findings: Finding[]): string {
  return findings.map((f) => `  ${f.file}:${f.line}  ${f.rule}`).join('\n');
}
