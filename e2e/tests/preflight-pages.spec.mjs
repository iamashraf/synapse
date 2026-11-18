// Demo-1 preflight, page health. After sign-in as the generated admin, each page is loaded with a document-level
// securitypolicyviolation listener injected before load, and every console error/warning and failed request is recorded.
// A page with any of them FAILs. A page whose screen is a placeholder ("not built yet") or whose API is absent is NOT YET with an owner.
// Rows go to PREFLIGHT_PAGES_RESULT. Nothing printed carries a query string, token or cookie.
import { test, chromium } from '@playwright/test';
import { writeFileSync, mkdirSync, chmodSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const { PREFLIGHT_USER: user, PREFLIGHT_PASSWORD: password, PREFLIGHT_CALL_ID: ended, PREFLIGHT_LIVE_ID: live,
  PREFLIGHT_PAGES_RESULT: out, PREFLIGHT_BASE: BASE = 'http://127.0.0.1:8900' } = process.env;
const rows = [];
const add = (step, verdict, note = '') => rows.push({ step, verdict, note });
const clean = (u) => { try { const x = new URL(u, BASE); return `${x.host}${x.pathname}`; } catch { return String(u).slice(0, 80); } };
const GW = 'gateway synapse-42', SCREENS = 'console-screens synapse-45', UI = 'console-ui synapse-f2';

// Evidence for the flows pages: results/flows-fail/ (git-ignored), dir 700, files 600, bodies only.
const EVID = fileURLToPath(new URL('../../results/flows-fail/', import.meta.url));
const saveFile = (name, text, secrets) => {
  const hit = secrets.find((x) => x && text.includes(x));
  if (hit) { writeFileSync(`${EVID}${name}.REFUSED.txt`, 'refused: the body holds a secret (token, password or csrf value)', { mode: 0o600 }); return; }
  writeFileSync(`${EVID}${name}`, text, { mode: 0o600 });
};
async function saveEvidence(context, r, kase, apis) {
  mkdirSync(EVID, { recursive: true, mode: 0o700 }); chmodSync(EVID, 0o700);
  const secrets = [password, process.env.PREFLIGHT_STAFF_TOKEN, ...(await context.cookies(BASE)).map((c) => c.value)].filter((x) => x && x.length > 3);
  const main = await r.page.locator('main, [role=main]').first().innerText({ timeout: 2000 }).catch(() => r.page.locator('body').innerText().catch(() => ''));
  saveFile(`${kase}-main.txt`, main, secrets);
  await r.page.screenshot({ path: `${EVID}${kase}.png`, fullPage: true }).then(() => chmodSync(`${EVID}${kase}.png`, 0o600)).catch(() => {});
  saveFile(`${kase}-console.json`, JSON.stringify(r.log, null, 1), secrets);
  saveFile(`${kase}-viewport.json`, JSON.stringify(r.page.viewportSize()), secrets);
  for (const [file, path] of apis) {
    const res = await context.request.get(`${BASE}${path}`).catch(() => null);
    if (res) saveFile(file, await res.text().catch(() => ''), secrets);
  }
}

// Loads one page in a fresh page of the same context and returns what went wrong, plus the page text.
async function visit(context, path, { beforeSignIn = false, settle = 2000 } = {}) {
  const page = await context.newPage();
  const bad = [], log = [];
  await page.addInitScript(() => {
    document.addEventListener('securitypolicyviolation', (e) =>
      (window.__csp = window.__csp || []).push({ d: e.violatedDirective, b: e.blockedURI, s: e.sourceFile }));
  });
  page.on('console', (m) => log.push({ type: m.type(), text: m.text().replace(/\?\S*/g, '').slice(0, 300) }));
  page.on('requestfailed', (r) => log.push({ failed: r.method(), path: clean(r.url()) }));
  page.on('response', (r) => { if (r.status() >= 400) log.push({ method: r.request().method(), path: clean(r.url()), status: r.status() }); });
  page.on('console', (m) => {
    if (m.type() !== 'error' && m.type() !== 'warning') return;
    if (beforeSignIn && /\b401\b/.test(m.text())) return; // the browser's own line for the expected 401
    bad.push(`console ${m.type()}: ${m.text().replace(/\?\S*/g, '').slice(0, 160)}`);
  });
  page.on('requestfailed', (r) => bad.push(`request failed: ${r.method()} ${clean(r.url())}`));
  page.on('response', (r) => {
    if (r.status() < 400 || (beforeSignIn && r.status() === 401 && r.url().includes('/api/me'))) return;
    bad.push(`response ${r.status()}: ${r.request().method()} ${clean(r.url())}`);
  });
  await page.goto(path);
  await page.waitForTimeout(settle);
  await page.waitForFunction(() => { const t = document.body.innerText; return t.length > 20 && !/loading your session/i.test(t); }, null, { timeout: 15000 }).catch(() => {});
  const csp = await page.evaluate(() => window.__csp || []);
  csp.forEach((v) => bad.push(`csp ${v.d} blocked ${clean(v.b)} from ${clean(v.s || '')}`));
  const text = await page.locator('body').innerText().catch(() => '');
  return { page, bad, text, log };
}

// What the page shows for the elements a check needs: counts, attached, box size, alerts, the end of the text.
async function diagnose(page, labels) {
  const parts = [`url ${page.url()}`];
  for (const l of labels) {
    const loc = page.getByLabel(l);
    const n = await loc.count().catch(() => -1);
    const box = n > 0 ? await loc.first().boundingBox().catch(() => null) : null;
    parts.push(`"${l}": count ${n}, attached ${n > 0}, box ${box ? `${Math.round(box.width)}x${Math.round(box.height)}` : 'none'}`);
  }
  parts.push(`regions ${await page.getByRole('region').count().catch(() => -1)}`);
  const alerts = await page.locator('[role=alert], :text-matches("could not|error", "i")').evaluateAll((els) => els.slice(0, 3).map((e) => (e.innerText || '').replace(/\s+/g, ' ').slice(0, 100))).catch(() => []);
  parts.push(`alerts [${alerts.join(' / ')}]`);
  const text = (await page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ');
  parts.push(`text end: ${text.slice(-300)}`);
  return parts.join('; ');
}

async function check(context, name, path, { owner, needs, ...opts } = {}) {
  const r = await visit(context, path, opts);
  try {
    if (opts.viaList) { // the hand-built URL may land on the list: open the flow from the list entry instead
      const hasCanvas = () => r.page.getByLabel('Flow canvas').first().isVisible().catch(() => false);
      if (!(await hasCanvas())) {
        await r.page.goto('/flows');
        // FlowsPanel: a button "Show versions of <flow>" opens the history; VersionHistory: a link "Open <flow> <version>"
        const version = new URL(path, 'http://x').searchParams.get('version') ?? '';
        await r.page.getByRole('button', { name: `Show versions of ${opts.viaList}` }).click({ timeout: 10000 }).catch(() => {});
        await r.page.getByRole('link', { name: `Open ${opts.viaList} ${version}` }).click({ timeout: 10000 }).catch(() => {});
        await r.page.getByLabel('Flow canvas').first().waitFor({ timeout: 10000 }).catch(() => {});
        r.text = await r.page.locator('body').innerText().catch(() => r.text);
      }
    }
    if (/not built yet/i.test(r.text)) return add(name, 'NOT YET', `screen is a placeholder, owner ${owner}`);
    if (needs && !(await needs(r.page))) return add(name, 'FAIL', `an expected element is not visible; ${await diagnose(r.page, ['Flow canvas', 'Step palette'])}`);
    add(name, r.bad.length ? 'FAIL' : 'PASS', [...new Set(r.bad)].slice(0, 6).join(' | '));
  } finally {
    if (opts.evidence) await saveEvidence(context, r, opts.evidence, opts.apis).catch((e) => console.log(`evidence not saved: ${e.message}`));
    await r.page.close();
  }
}

test('demo-1 preflight pages', async () => {
  test.setTimeout(5 * 60 * 1000);
  const browser = await chromium.launch({ channel: 'chromium', args: ['--mute-audio'] });
  const context = await browser.newContext({ baseURL: BASE, viewport: { width: 1440, height: 900 } });
  try {
    await check(context, 'page /login (before sign in)', '/login', { beforeSignIn: true });
    const p = await context.newPage();
    try {
      await p.goto('/');
      await p.getByLabel(/user/i).fill(user, { timeout: 10000 });
      await p.getByLabel(/password/i).fill(password, { timeout: 10000 });
      await p.getByRole('button', { name: /sign in|log in/i }).click({ timeout: 10000 });
      await p.getByLabel(/password/i).waitFor({ state: 'detached', timeout: 15000 });
      await p.waitForFunction(() => { const t = document.body.innerText; return t.length > 20 && !/loading your session/i.test(t); }, null, { timeout: 15000 }).catch(() => {});
      if (/could not load your session/i.test(await p.locator('body').innerText())) {
        add('signed-in app loads for the page checks', 'FAIL', 'the page says it could not load the session after sign-in (see "session survives")'); return;
      }
    } catch { add('sign in for the page checks', 'FAIL', 'this web build has no working sign-in form'); return; }
    await p.close();

    const callsApi = (await context.request.get(`${BASE}/api/calls?state=all`)).status();
    const callOwner = callsApi === 404 ? GW : SCREENS;
    await check(context, 'page /wall', '/wall', { owner: callsApi === 404 ? GW : SCREENS });
    if (callsApi === 404) {
      add('page /wall/<live call>', 'NOT YET', `GET /api/calls absent, owner ${GW}`);
      add('page /wall/<ended call>', 'NOT YET', `GET /api/calls absent, owner ${GW}`);
    } else {
      await check(context, 'page /wall/<live call>', `/wall/${live}`, { owner: callOwner });
      await check(context, 'page /wall/<ended call>', `/wall/${ended}`, { owner: callOwner });
    }

    const fl = await context.request.get(`${BASE}/api/flows`);
    if (fl.status() !== 200) {
      for (const n of ['page /flows', 'page /flows/<flow> read-only', 'page /flows/<flow> latest as admin'])
        add(n, fl.status() === 404 ? 'NOT YET' : 'FAIL', fl.status() === 404 ? `GET /api/flows absent, owner ${UI}` : `GET /api/flows status ${fl.status()}`);
    } else {
      const flows = (await fl.json()).items;
      const f = flows.find((x) => x.versions.length);
      const versions = f ? f.versions.map((v) => v.version).sort() : [];
      const latest = versions.at(-1);
      const vr = f ? await context.request.get(`${BASE}/api/flows/${f.name}/versions/${latest}`) : null;
      await check(context, 'page /flows', '/flows', { owner: UI });
      const evApis = (v) => [['api-flows.json', '/api/flows'], [`api-flow-${f.name}-${v}.json`, `/api/flows/${f.name}/versions/${v}`], ['api-catalogue.json', '/api/catalogue']];
      const older = 'page /flows/<flow> read-only (older version)', admin = 'page /flows/<flow> latest as admin (canvas and palette)';
      const appears = (label) => (pg) => pg.getByLabel(label).first().waitFor({ timeout: 10000 }).then(() => true, () => false);
      if (!f || vr.status() !== 200) {
        const why = 'flows page (no version in the preflight flows store)';
        add(older, 'NOT YET', why); add(admin, 'NOT YET', why);
      } else {
        if (versions.length > 1) await check(context, older, `/flows/${f.name}?version=${versions[0]}`, { owner: UI, viaList: f.name, needs: appears('Flow canvas'),
          evidence: 'flows-older', apis: evApis(versions[0]) });
        else add(older, 'NOT YET', 'needs two versions');
        await check(context, admin, `/flows/${f.name}?version=${latest}`, {
          owner: UI, viaList: f.name, evidence: 'flows-latest', apis: evApis(latest), needs: async (pg) => (await appears('Flow canvas')(pg)) && (await pg.getByRole('button', { name: 'Add step' }).isVisible()) });
      }
    }
    await check(context, 'page /lines', '/lines', { owner: UI });
    await check(context, 'page /settings', '/settings', { owner: SCREENS });
    await check(context, 'page /nope (not found)', '/nope', {});

    // SSE: the stream stays open and the wall never shows the paused banner for 30 s
    const ac = new AbortController();
    const cookie = (await context.cookies(BASE)).map((c) => `${c.name}=${c.value}`).join('; ');
    const res = await fetch(`${BASE}/api/events`, { headers: { cookie }, signal: ac.signal }).catch(() => null);
    const sse = 'live stream stays up 30 s, wall shows no disconnected banner';
    if (!res || res.status === 404) { add(sse, 'NOT YET', `GET /api/events absent, owner ${GW}`); }
    else if (res.status !== 200) { add(sse, 'FAIL', `GET /api/events status ${res.status}`); }
    else {
      let closed = false;
      (async () => { try { for await (const _ of res.body) { /* drain */ } closed = !ac.signal.aborted; } catch { closed = !ac.signal.aborted; } })();
      const w = await visit(context, '/wall', { settle: 500 });
      let banner = false;
      for (let i = 0; i < 30 && !banner; i++) {
        await w.page.waitForTimeout(1000);
        banner = (await w.page.getByText(/live updates paused|disconnected/i).count()) > 0;
      }
      ac.abort();
      await w.page.close();
      add(sse, banner || closed ? 'FAIL' : 'PASS', banner ? 'the wall showed the paused banner' : closed ? 'the event stream closed' : '');
    }
  } finally {
    console.log(`flows evidence folder: ${EVID}`);
    writeFileSync(out, JSON.stringify(rows));
    await browser.close();
  }
});
