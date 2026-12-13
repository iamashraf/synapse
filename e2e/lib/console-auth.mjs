// Console URL, roster sign-in and JSON reads for the e2e callers. Passwords are never printed or saved.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { ROLES, parseRoster } from './roles.mjs';

const REPO = resolve(import.meta.dirname, '../..');
export const CONSOLE = process.env.DEMO_CONSOLE ?? 'http://127.0.0.1:8900';
// .secrets/ is gitignored and absent from a fresh worktree: point DEMO_ROSTER at a copy.
const ROSTER = process.env.DEMO_ROSTER ?? `${REPO}/.secrets/demo/demo-roster.md`;
export const roster = () => parseRoster(readFileSync(ROSTER, 'utf8'));

// Console sign-in over the API (login returns 204, CSRF comes from GET /api/me) for the browser context, so the UI opens signed in.
export async function signIn(context, role) {
  const user = ROLES[role] ?? role, pw = roster()[user]; // role key, or a roster user name such as 'demo-admin-sup'
  if (!pw) throw new Error(`no roster password for ${user} (set DEMO_ROSTER)`);
  const r = await context.request.post(`${CONSOLE}/api/login`, { data: { username: user, password: pw }, headers: { origin: new URL(CONSOLE).origin } });
  if (r.status() !== 204) throw new Error(`sign in as ${role} answered ${r.status()}, expected 204`);
  return (await (await context.request.get(`${CONSOLE}/api/me`)).json()).csrf;
}

// JSON read through the signed-in browser context. Never logs a body.
export async function getJson(context, consoleUrl, path) {
  const r = await context.request.get(`${consoleUrl}${path}`);
  if (!r.ok()) throw new Error(`GET ${path} answered ${r.status()}`);
  return r.json();
}

// A request context (from playwright's `request`) signed in as the seeded operator (scripts/seed staff): a fresh stack has no demo roster.
export async function operatorApi(request) {
  const op = readFileSync(`${REPO}/.secrets/seed/console.env`, 'utf8').split('[operator]')[1].split('\n').map((l) => l.split('\t')).find((t) => t[0] === 'user');
  const api = await request.newContext();
  const signed = await api.post(`${CONSOLE}/api/login`, { data: { username: op[1], password: op[2].trim() }, headers: { origin: new URL(CONSOLE).origin } });
  if (signed.status() !== 204) throw new Error(`console sign-in answered ${signed.status()}`);
  return api;
}

// Why a call record (GET /api/calls/{id}) shows no started flow, or null. No line or flow means call-state faulted at the start
// and handed the call to a person: the greeting still plays, so a call check must not pass on that alone.
export const flowFault = (rec) => (rec.line && rec.flow ? null : `call ${rec.id} started no flow (line ${rec.line ?? 'none'}, flow ${rec.flow ?? 'none'}): is a studio agent live? (scripts/studio_reset.sh base --yes --seed-only)`);
