// Demo-3 specs for what is on integration-3. Run against the stack that scripts/preflight_demo3.py checked:
//   npx playwright test tests/demo3.spec.mjs --project=demo3
// Reads the roster (secrets/demo-roster.md, never printed). Starts, resets and writes nothing, except the routing-mode PUT (gated behind
// DEMO3_ALLOW_WRITES=1, skipped by default) that sets the mode it just read. NO model is called by any spec in this file, so no spend guard is needed. Live (needs the running console): all of
// them. Live MODEL (paid, needs the owner-approved run and a spend guard): none active; the fixme specs name theirs.
// test.fixme titles carry the branch to switch on after its merge.
import { test, expect, chromium } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { ROOT } from '../lib/caller.mjs';
import { creds } from '../lib/flow.mjs';
import { leaks } from '../lib/console.mjs';

const CONSOLE = process.env.PREFLIGHT_CONSOLE ?? 'http://127.0.0.1:8900';
const ROLES = { admin: 'demo-admin-1', supervisor: 'demo-sup-1', agent: 'demo-agent-1' };
const MATRIX = { // path -> status per role (synapse/console/routes_table.py)
  '/api/routing/mode': { admin: 200, supervisor: 200, agent: 403 },
  '/api/alerts': { admin: 403, supervisor: 200, agent: 403 },
  '/api/team/presence': { admin: 403, supervisor: 200, agent: 403 },
  '/api/queue/overview': { admin: 403, supervisor: 200, agent: 403 },
  '/api/tools': { admin: 200, supervisor: 403, agent: 403 },
};

const roster = () => Object.fromEntries(readFileSync(`${ROOT}/secrets/demo-roster.md`, 'utf8').split('\n').map((l) => l.split('|').map((c) => c.trim()))
  .filter((c) => c.length === 8 && c[1].startsWith('demo-')).map((c) => [c[1], c[5]]));

async function signIn(role) {
  const context = await (await chromium.launch({ channel: 'chromium' })).newContext({ baseURL: CONSOLE });
  const r = await context.request.post('/api/login', { data: { username: ROLES[role], password: roster()[ROLES[role]] }, headers: { origin: new URL(CONSOLE).origin } });
  expect(r.status(), `sign in as ${role}`).toBe(204);  // no body; the CSRF token comes from /api/me
  return { context, csrf: (await (await context.request.get('/api/me')).json()).csrf };
}

test('RBAC matrix: each role gets the status the route table gives it', async () => {
  for (const role of Object.keys(ROLES)) {
    const { context } = await signIn(role);
    for (const [path, want] of Object.entries(MATRIX)) {
      expect((await context.request.get(path)).status(), `${role} ${path}`).toBe(want[role]);
    }
    await context.browser().close();
  }
});

// A console WRITE: skipped unless DEMO3_ALLOW_WRITES=1.
test('routing mode API: read, set the same value back, read again', async () => {
  test.skip(process.env.DEMO3_ALLOW_WRITES !== '1', 'writes the routing mode; set DEMO3_ALLOW_WRITES=1');
  const { context, csrf } = await signIn('supervisor');
  const { mode } = await (await context.request.get('/api/routing/mode')).json();
  expect([0, 1, 2]).toContain(mode);
  const put = await context.request.put('/api/routing/mode', { data: { mode }, headers: { 'x-csrf-token': csrf } });
  expect(put.status()).toBe(200);
  expect((await (await context.request.get('/api/routing/mode')).json()).mode).toBe(mode);
  expect((await context.request.put('/api/routing/mode', { data: { mode: 3 }, headers: { 'x-csrf-token': csrf } })).status(), 'out of range').toBe(422);
  await context.browser().close();
});

for (const [path, heading] of [['/team', /team/i], ['/queue', /queue/i], ['/alerts', /alerts/i]]) {
  test(`supervisor screen ${path} renders from the real API (fixtures off) and leaks nothing`, async () => {
    const { context } = await signIn('supervisor');
    const page = await context.newPage();
    const bodies = [];
    page.on('response', async (r) => { if (r.url().startsWith(`${CONSOLE}/api/`) && !/event-stream/.test(r.headers()['content-type'] ?? '')) bodies.push(await r.text().catch(() => '')); });
    await page.goto(path);
    await expect(page.getByRole('heading', { name: heading }).first()).toBeVisible({ timeout: 30000 });
    const c = creds('C1001'), card = '4111111111111111';
    expect(leaks(bodies.join('\n'), { pin: c.pin, card, last4: c.last4 })).toEqual([]);
    await context.browser().close();
  });
}

test('RAG answer path through the API: a cited passage for a seeded question', async () => {
  const { PREFLIGHT_KNOWLEDGE_URL: kb, PREFLIGHT_CALL_ID: id, PREFLIGHT_CALL_TOKEN: tok } = process.env;
  test.skip(!(kb && id && tok), 'needs PREFLIGHT_KNOWLEDGE_URL and a live call (the knowledge service publishes no host port); search only, no model');
  const r = await fetch(`${kb}/search`, { method: 'POST', headers: { authorization: `Bearer ${tok}`, 'content-type': 'application/json' },
    body: JSON.stringify({ call_id: id, query: 'What is the daily ATM withdrawal limit?', tier: 'unverified' }) });
  const body = await r.json();
  expect(r.status).toBe(200);
  expect(body.status).toBe('ok');
  expect(body.passages.some((p) => p.document)).toBe(true);
});

// Not on int-3: each is switched on by removing .fixme after the named branch merges.
test.fixme('studio chat API with a fake model: needs a studio fake-model posture (none on int-3); the live-model variant needs STUDIO_ANTHROPIC_KEY_FILE and the studio spend cap [live model, paid]', async () => {});
test.fixme('quality screen /quality [review.read is in no ROLE_PERMISSIONS on int-3; branch: the quality backend, not yet named]', async () => {});
test.fixme('tools lifecycle through the console UI: draft, approve, canary, activate [branch: tools-ui-r]', async () => {});
test.fixme('routing mode page in the console [branch: routing-ui-r]', async () => {});
test.fixme('studio page in the console [branch: studio-ui-r]', async () => {});
test.fixme('registered connector tool call returns and writes the tools-audit file [branches: tools-registry-r2 + tools-runtime-r2]', async () => {});
test.fixme('voice opt-in enrol, verify by voice, erase (consent row gone) [branches: voice-optin + voice-optin-b3]', async () => {});
test.fixme('chat verification with a typed secret, then chat switches to call [branch: chat-verify-v3]', async () => {});
test.fixme('caller page with 10 simultaneous lines [branches: caller-page-r + caller-ui-fix-r + a customer compose service, not built]', async () => {});
test.fixme('human-feel turn-taking [branch: turn-taking-r2]', async () => {});
test.fixme('cost per role in the console [branches: model-cost-roles-r + cost-ui-r]', async () => {});
test.fixme('the same specs over https with STACK_MTLS=1 [branches: mtls-pin-r + mtls-hops-r2; run scripts/prove_mtls_compose.py first]', async () => {});
test.fixme('listen-in / whisper on the supervisor wall [no branch: not proven on int-3, owner to name one]', async () => {});
