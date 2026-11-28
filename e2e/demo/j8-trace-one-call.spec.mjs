// Demo j8: run it and trace one call, narrated, the developer's view. Four seats in order: `terminal` (a drawn page, not a live terminal: the start commands, real `stack.sh status`,
// health routes and `pki.py status` output captured by this take, shown on a plain page), `caller` (one voice call on Loans and rates, a test WAV
// as the microphone), `console` (supervisor: the call on the wall, its call page, the LLM cost panel and page, Audit log Verify chain) and
// `langfuse` (the call's trace: agent_session, eou_detection, llm_node, function_tool; a masked number). Storyboard: demos/j8-trace-one-call/README.md.
// Proof moments: "running healthy" on every status line, 200 from both health routes, the certificate expiries, "On a call" then "Call ended",
// the call's Flow `product_line@vN`, the Path, Trace id and Open trace, the cost panel, "Chain verified.", the four span names on the trace.
// Spends one voice call (model requests). Writes nothing else: no start, stop, rotation or seed is run; the commands it runs are read-only.
// Refuses without DEMO_CONFIRM=1. Refuses before the console marker unless Verify chain reads verified (run j6 first: it makes the chain call).
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md npx playwright test -c demo/playwright.config.mjs --headed demo/j8-trace-one-call.spec.mjs
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/j8-trace-one-call demos/j8-trace-one-call/j8-trace-one-call-demo.mp4 --seat terminal=$DEMO_OUT/j8-trace-one-call/terminal.webm
//   --seat caller=$DEMO_OUT/j8-trace-one-call/caller.webm,$DEMO_OUT/j8-trace-one-call/call-audio.webm --seat console=$DEMO_OUT/j8-trace-one-call/console.webm --seat langfuse=$DEMO_OUT/j8-trace-one-call/langfuse.webm
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 runs the terminal seat with placeholder output and the console seat on a
// fixture call; the caller page and Langfuse are live only and never opened. The Langfuse password is read from its file into the field
// (type=password) before that seat's marker; it is never printed, logged or shown.
import { readFileSync, existsSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { test, expect, signIn, useRole, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { MIXER_INIT, say as callerSay, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines, fixtureRunOk, writeCueLog } from './narrate.mjs';
import { card, chapterCard, LOOK } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';

const ID = 'j8-trace-one-call';
const REPO = new URL('../..', import.meta.url).pathname;
const LANGFUSE = process.env.DEMO_LANGFUSE ?? 'https://127.0.0.1:3000'; // keep 127.0.0.1: the session cookie is bound to it. https with STACK_MTLS=1
const LF_USER = process.env.DEMO_LANGFUSE_USER ?? 'admin@synapse.local'; // tutorial 09
const LF_PASSWORD_FILE = process.env.DEMO_LANGFUSE_PASSWORD_FILE ?? `${REPO}/.secrets/langfuse/admin_password`; // ADR 0110
const WAV = process.env.DEMO_CALLER_WAV ?? `${REPO}/e2e/demo/wav/caller-loans.wav`; // the committed test caller for the loans line
const MTLS = process.env.STACK_MTLS ?? '1';
const SPANS = ['agent_session', 'eou_detection', 'llm_node', 'function_tool']; // livekit-agents span names (voice/agent_activity.py, audio_recognition.py)
const MASKED = /\[number withheld\]/; // synapse/tracing.py mask_text: amounts and long numbers (the line names this token only)

// call ids and trace ids (12+ hex digits, or the short form "Call ab12") are cut to dots plus their last 4 characters as soon as they enter the DOM,
// so no frame shows a full id and a lit row stays legible. Used on the console and on Langfuse (j1's script)
const BLUR_IDS = `const mask = (t) => t.replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
  for (const el of document.querySelectorAll('h1, h2, h3, span, div, td, a')) {
    if ([...el.childNodes].some((c) => c.nodeType !== 3) || !/^\\s*Call [0-9a-f]{4}\\s*$/.test(el.textContent)) continue;
    const last = el.lastChild; last.nodeValue = last.nodeValue.replace(/[0-9a-f]{4}(\\s*)$/, '••••$1');
  }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;
// the call panel lists the browser's virtual test devices: shown as "Test microphone" / "Test speaker" (j2)
const RELABEL = `const fix = () => { if (!document.body) return; const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); for (let n = w.nextNode(); n; n = w.nextNode()) { const v = n.nodeValue.replace('Fake Default Audio Input', 'Test microphone').replace('Fake Default Audio Output', 'Test speaker'); if (v !== n.nodeValue) n.nodeValue = v; } }; new MutationObserver(fix).observe(document, { childList: true, subtree: true, characterData: true });`;
// the page-load cover under the mixer's sync marker, so the video never shows the bare page (j2)
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;

// command output for the screen: hex ids and the home folder cut, no colour codes
const tidy = (text) => text.replace(/\x1b\[[0-9;]*m/g, '').replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4)).replaceAll(process.env.HOME ?? '\0', '~').trimEnd();
// a read-only command from the repo root; its stdout and exit code (stderr holds the mode banners)
function runCmd(file, args, env = {}) {
  try { return { out: execFileSync(file, args, { cwd: REPO, encoding: 'utf8', timeout: 60000, env: { ...process.env, ...env }, stdio: ['ignore', 'pipe', 'ignore'] }), code: 0 }; }
  catch (e) { return { out: String(e.stdout ?? ''), code: e.status ?? 1 }; }
}

// one terminal screen: a prompt line with the command, its output, an optional note. Plain page, console light look, element.style only
const term = (page, { cmd, out = '', note = '' }) => page.evaluate(([s, L]) => {
  document.getElementById('term')?.remove();
  const mk = (parent, css, text, id) => { const e = document.createElement('div'); e.style.cssText = css; if (text) e.textContent = text; if (id) e.id = id; parent.append(e); return e; };
  const root = mk(document.body, `position:fixed;inset:0;background:${L.bg};display:flex;align-items:center;justify-content:center;font-family:${L.font};`, '', 'term');
  const box = mk(root, `width:1080px;background:${L.surface};border:1px solid ${L.border};border-radius:12px;box-shadow:0 8px 24px rgba(21,26,25,.16);padding:28px 36px;`);
  mk(box, `color:${L.muted};font-size:16px;margin-bottom:10px;`, 'Real output, captured during this take (repo root)');
  mk(box, `font:600 20px ui-monospace,Menlo,monospace;color:${L.text};white-space:pre-wrap;`, s.cmd.split('\n').map((c) => `$ ${c}`).join('\n'), 'term-cmd');
  if (s.out) mk(box, `font:15px/1.45 ui-monospace,Menlo,monospace;color:${L.text};white-space:pre;margin-top:14px;max-height:440px;overflow:hidden;`, s.out, 'term-out');
  if (s.note) mk(box, `color:${L.accent};font-size:18px;font-weight:600;margin-top:16px;`, s.note, 'term-note');
}, [{ cmd, out, note }, LOOK]);

test(`${ID} run it and trace one call: health, one voice call, its call page, cost, audit chain, its Langfuse trace`, async ({ kase }) => {
  test.setTimeout(25 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this makes a live voice call (model requests) and signs in to the shared Langfuse. Set DEMO_CONFIRM=1.');
  if (!FIXTURES) for (const f of [WAV, LF_PASSWORD_FILE]) if (!existsSync(f)) throw new Error(`missing ${f === WAV ? 'the caller WAV' : 'the Langfuse admin password file'}: ${f}`);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag stays on screen
  const pages = [];
  let callId = '', saved = 0, callPage = null, ns = null;

  try {
    // the console first, off camera: the wall lists an ended call only if it was open while the call was live
    const con = await kase.open('console', { initScript: BLUR_IDS });
    const s = con.page;
    pages.push(s);
    await signIn(con.context, 'supervisor');
    await s.goto(`${CONSOLE}/wall`);
    await useRole(s, 'supervisor');
    await mark(s);
    if (!FIXTURES) { // Verify chain must already read verified (j6 makes the chain call); checked here so a refusal comes before any marker
      const v = await con.context.request.get(`${CONSOLE}/api/audit/verify`);
      const st = v.ok() ? (await v.json()).status : `HTTP ${v.status()}`;
      if (st !== 'verified') throw new Error(`refused: Verify chain reads "${st}", not verified. Run j6 first (it makes the one connector call the chain needs), then this take`);
    }

    await test.step('open, and 1 start it and check it (terminal)', async () => {
      const t = (await kase.open('terminal')).page;
      pages.push(t);
      await t.setContent('<!doctype html><title>Terminal</title><body style="margin:0"></body>');
      await mark(t);
      await t.bringToFront();
      const nt = narrator(kase, lines, { page: t, seat: 'terminal', ...opts });
      await nt.marker();
      await card(t, { title: 'One call, from a local stack to its trace', subtitle: 'Health, the call page, the spans in Langfuse', tag: 'Demo data' }, { n: nt, say: ['cold-1', 'cold-2'] });
      const px = await t.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize);
      expect(px, 'captions are 22 px').toBe('22px');
      await card(t, { title: 'Run it and trace one call', subtitle: 'Synapse Bank and its callers are fictional.', tag: 'Demo data' }, { n: nt, say: ['title', 'problem'] });
      await chapterCard(t, nt, { num: 1, title: 'Start it and check it', subtitle: 'Commands and their real output, captured during the take' }, { ms: 2400 });

      await term(t, { cmd: 'scripts/setup.sh\nSTACK_DEMO=1 STACK_MTLS=1 scripts/stack.sh up\nSTACK_DEMO=1 STACK_MTLS=1 scripts/stack.sh seed', note: 'Not run in this take: the stack is already up. The next screens show real output captured during the take.' }); // docs/tutorial 02 and 04
      await nt.point('t-start', t.locator('#term-cmd'), { hold: 1500 });
      await nt.point('t-skip', t.locator('#term-note'), { hold: 1200 });

      const st = FIXTURES ? { out: '(dry run: not run)', code: 0 } : runCmd(`${REPO}/scripts/stack.sh`, ['status'], { STACK_DEMO: '1', STACK_MTLS: MTLS });
      if (!FIXTURES) {
        const rows = st.out.trim().split('\n').filter((l) => /^\S+\s+(running|absent|exited|stopped|created)/.test(l));
        expect(st.code, 'stack.sh status exits 0: every service running and healthy').toBe(0);
        expect(rows.length, 'stack.sh status lists the services').toBeGreaterThan(5);
        expect(rows.filter((l) => !/running healthy/.test(l)), 'every status line reads running healthy').toEqual([]);
      }
      await term(t, { cmd: `STACK_DEMO=1 STACK_MTLS=${MTLS} scripts/stack.sh status`, out: tidy(st.out) });
      await nt.point('t-status', t.locator('#term-cmd'), { hold: 1000 });
      await nt.point('t-status-ok', t.locator('#term-out'), { hold: 3000 });

      // the two health routes on host ports, by real curl (call-state needs a client certificate under mTLS; memory publishes no host port: both are in status).
      // The status code is printed on its own last line (-w); https uses the local CA, as a browser that trusts it does
      const curls = [[`${CONSOLE}/api/health`], [`${LANGFUSE}/api/public/health`]].map(([url]) => [...(url.startsWith('https') ? ['--cacert', '.pki/ca/ca.crt'] : []), '-sS', '-m', '15', '-w', '\\n%{http_code}', url]);
      const shown = (args) => `curl ${args.map((a) => (a.includes('%') ? `'${a}'` : a)).join(' ')}`;
      const health = curls.map((args) => {
        if (FIXTURES) return '(dry run: not run)';
        const r = runCmd('curl', args);
        const code = r.out.trim().split('\n').at(-1);
        expect(code, `${args.at(-1)} answers 200 (curl exit ${r.code})`).toBe('200');
        return tidy(r.out);
      });
      await term(t, { cmd: curls.map(shown).join('\n'), out: health.join('\n\n') });
      await nt.point('t-health', t.locator('#term-out'), { hold: 2500 });

      const certs = FIXTURES ? { out: '(dry run: not run)', code: 0 } : runCmd(`${REPO}/.venv/bin/python`, ['scripts/pki.py', 'status']);
      if (!FIXTURES) {
        expect(certs.code, 'pki.py status exits 0: no certificate inside its renewal margin').toBe(0);
        expect(certs.out, 'pki.py status lists expiries').toMatch(/expires \d{4}-\d\d-\d\d/);
      }
      await term(t, { cmd: '.venv/bin/python scripts/pki.py status', out: tidy(certs.out) });
      await nt.point('t-certs', t.locator('#term-out'), { hold: 2500 });
      await nt.point('t-certs-note', t.locator('#term-out'), { hold: 1200 }); // "the dates" are the lit output
      await kase.shot(t, '01-terminal');
    });

    await test.step('1b the Overview page (an admin console)', async () => {
      const ov = await kase.open('overview', { initScript: BLUR_IDS });
      const o = ov.page;
      pages.push(o);
      await signIn(ov.context, 'demo-admin-sup'); // admin + supervisor: the cost, quality and audit cards need the supervisor role
      await o.goto(`${CONSOLE}/overview`);
      await useRole(o, 'demo-admin-sup');
      await expect(o.getByRole('heading', { name: 'Overview', level: 1 }), 'the Overview page').toBeVisible({ timeout: 30000 });
      await mark(o);
      await o.bringToFront();
      const no = narrator(kase, lines, { page: o, seat: 'overview', ...opts });
      await no.marker();
      await no.point('o-overview', o.getByRole('main'), { hold: 2500 });
      await kase.shot(o, '01b-overview');
      await card(o, { title: 'Next: one call', tag: 'Demo data' }, { ms: 1200, keep: true }); // a still end for this seat
    });

    if (!FIXTURES) await test.step('2 one call (the customer page)', async () => {
      const cp = await kase.open('caller', { initScript: MIXER_INIT + COVER + RELABEL });
      const page = callPage = cp.page;
      pages.push(page);
      await page.goto(CALLER);
      await mark(page);
      await page.bringToFront();
      const nc = narrator(kase, lines, { page, seat: 'caller', ...opts });
      await nc.marker(); // the mixer's recorder marker (call-audio.json shares it)
      await page.evaluate(() => document.getElementById('demo-card')?.remove()); // the load cover
      await chapterCard(page, nc, { num: 2, title: 'Make one call', subtitle: 'The customer page, with a test voice' }, { ms: 2400 });
      const callPanel = page.getByRole('region', { name: 'Call us' });
      const radio = page.getByRole('radio', { name: /^Loans and rates/ });
      await expect(radio, 'the Loans and rates line is offered').toBeVisible({ timeout: 30000 });
      await nc.show('c-line', page.locator('label', { has: radio }), () => radio.check(), { actAt: 2500, hold: 1000, pad: 4 });
      const callBtn = callPanel.getByRole('button', { name: 'Call us', exact: true });
      const before = await liveIds(con.context, CONSOLE);
      let clicked = 0;
      await nc.show('c-call', callBtn, async () => { await clearPointer(page); clicked = Date.now(); await callBtn.click(); }, { actAt: 2600, hold: 300 }); // the click ends the line: the greeting must not start under it
      await expect(callPanel.getByText('On a call').first(), 'the call is live').toBeVisible({ timeout: 60000 });
      callId = await newLiveCall(con.context, CONSOLE, before);
      await waitAgentTurn(page, clicked); // the greeting, then quiet
      await nc.say('c-ask');
      const { end } = await callerSay(page, WAV, 'question');
      await pause(page, 1100);
      const w = await nc.say('c-wait', { wait: false });
      await page.waitForFunction((since) => window.__mix.lastLoud > since, end, { timeout: 120000, polling: 150 });
      await waitAgentTurn(page, end, { quietMs: 2500 }); // the answer (and a hand-off line before it) finished
      await w.done();
      const turns = (await getJson(con.context, CONSOLE, `/api/calls/${callId}`)).transcript ?? [];
      expect(turns.some((x) => x.who === 'agent'), 'the assistant answered on this call').toBe(true);
      expect(turns.filter((x) => x.who !== 'agent').map((x) => x.text).join(' '), 'the test voice was heard asking about loans or rates (the c-ask line says so)').toMatch(/loan|rate|interest|borrow/i);
      const endBtn = callPanel.getByRole('button', { name: 'End call', exact: true });
      await nc.show('c-end', endBtn, async () => { await clearPointer(page); await endBtn.click(); }, { actAt: 2000, hold: 1500 });
      await expect(callPanel.getByText('Call ended').first(), 'the call ended').toBeVisible({ timeout: 30000 });
      await kase.shot(page, '02-call-ended');
      saved = await saveCallAudio(page, kase.dir);
      await card(page, { title: 'Next: the console', tag: 'Demo data' }, { ms: 1200, keep: true }); // the seat ends on a still card: nothing changes under the next seat
    });

    await test.step('3 find it in the console', async () => {
      await s.bringToFront();
      ns = narrator(kase, lines, { page: s, seat: 'console', ...opts });
      await ns.marker();
      await chapterCard(s, ns, { num: 3, title: 'Find the call', subtitle: 'The console, signed in as a supervisor' }, { say: 's-seat' });
      const filter = (name) => s.getByRole('button', { name, exact: true });
      await ns.show('s-ended', filter('Ended'), () => filter('Ended').click(), { actAt: 2500, hold: 1500, pad: 1 });
      const row = FIXTURES ? s.getByTestId('wall-row').filter({ hasText: 'g8c4' }) : s.getByTestId('wall-row').first(); // newest first; offline, the fixture's ended call with a trace link
      await expect(row, 'the ended call is on the wall').toBeVisible({ timeout: 60000 });
      await ns.show('s-row', row, async () => { await clearPointer(s); await row.click(); }, { actAt: 3000, hold: 1500, pad: 1 });
      await expect(s.getByTestId('call-detail-ended'), 'the call page says the call ended').toBeVisible({ timeout: 30000 });
      if (!FIXTURES) expect(s.url(), 'the opened row is the call this take made').toContain(callId);
      const fact = (label) => { const dt = s.locator('dt').filter({ hasText: new RegExp(`^${label}$`) }); return { dt, dd: dt.locator('xpath=following-sibling::dd[1]') }; };
      const flow = fact('Flow');
      if (!FIXTURES) await expect(flow.dd, 'the flow and its version').toContainText(/product_line@v\d+/);
      await ns.point('s-flow', together(flow.dt, flow.dd), { hold: 2000, pad: 2 });
      const path = s.getByRole('region', { name: 'Path', exact: true });
      await path.evaluate((el) => { el.style.scrollMarginTop = '64px'; el.scrollIntoView({ block: 'start' }); });
      await expect(s.getByTestId('call-detail-path-item').first(), 'the path lists steps').toBeVisible();
      await ns.point('s-path', path, { hold: 1500 });
      const tid = fact('Trace id'), open = s.getByRole('link', { name: 'Open trace' });
      if (!FIXTURES) {
        await expect(tid.dd, 'the call page shows its trace id').toBeVisible();
        await expect(open, 'Open trace is shown (CONSOLE_TRACE_URL is set)').toBeVisible();
      }
      if (await tid.dt.isVisible()) {
        await tid.dt.evaluate((el) => el.scrollIntoView({ block: 'center' }));
        await ns.point('s-trace', (await open.isVisible()) ? together(tid.dt, tid.dd, open) : together(tid.dt, tid.dd), { hold: 2000, pad: 2 });
      } else console.log('fixture call without a trace: the s-trace beat is skipped');
      const cost = s.getByRole('region', { name: 'LLM cost' });
      await cost.evaluate((el) => { el.style.scrollMarginTop = '64px'; el.scrollIntoView({ block: 'start' }); });
      if (!FIXTURES) await expect(cost.getByTestId('cost-total'), 'the call has a cost total').toBeVisible({ timeout: 60000 });
      await kase.shot(s, '03-call-page');
      await ns.point('s-cost', cost, { hold: 2500 });
      const costLink = s.getByRole('link', { name: 'LLM cost', exact: true }).first();
      await ns.show('s-costpage', costLink, async () => { await clearPointer(s); await costLink.click(); }, { actAt: 1500, hold: 800 });
      await expect(s.getByRole('heading', { name: 'LLM cost' })).toBeVisible({ timeout: 30000 });
      const byRole = s.getByRole('region', { name: 'By role' });
      await expect(byRole).toBeVisible();
      await ns.point('s-byrole', byRole, { hold: 2500 });
      const auditLink = s.getByRole('link', { name: 'Audit log', exact: true }).first();
      await ns.show('s-audit', auditLink, async () => { await clearPointer(s); await auditLink.click(); }, { actAt: 1500, hold: 800 });
      await expect(s.getByRole('heading', { name: 'Audit log' })).toBeVisible({ timeout: 30000 });
      const verify = s.getByRole('button', { name: 'Verify chain' });
      await ns.show('s-verify', verify, async () => { await clearPointer(s); await verify.click(); }, { actAt: 2200, hold: 1200 });
      const ok = s.getByText('Chain verified.');
      if (!FIXTURES) await expect(ok, 'Verify chain reads Chain verified.').toBeVisible({ timeout: 30000 });
      const banner = s.locator('.audit-verify');
      await kase.shot(s, '04-chain');
      await ns.point('s-chain', banner, { hold: 3000 });
      if (!FIXTURES) await card(s, { title: 'Next: the trace in Langfuse', tag: 'Demo data' }, { ms: 1200, keep: true }); // a still end for this seat
    });

    if (!FIXTURES) await test.step('4 read its trace (Langfuse)', async () => {
      const detail = await getJson(con.context, CONSOLE, `/api/calls/${callId}`);
      const link = detail.trace_url;
      expect(link, 'the call page has an Open trace link').toMatch(/\/project\/synapse\/traces\/[0-9a-f]{32}$/);
      if (new URL(link).origin !== new URL(LANGFUSE).origin) console.log(`candidate defect: Open trace points at ${new URL(link).origin}, Langfuse is served at ${new URL(LANGFUSE).origin} (CONSOLE_TRACE_URL in scripts/stack.sh)`);
      const traceUrl = `${LANGFUSE}${new URL(link).pathname}`; // stays on /project/synapse/...: never the org or project picker (the sibling project tenant shares this Langfuse)
      const lf = await kase.open('langfuse', { initScript: BLUR_IDS });
      const l = lf.page;
      pages.push(l);
      l.setDefaultTimeout(30000);
      // off camera, before this seat's marker: sign in with the password read from its file into a password field; nothing is printed
      await l.goto(`${LANGFUSE}/auth/sign-in`);
      await l.getByLabel('Email').fill(LF_USER);
      const pw = l.getByLabel('Password');
      await expect(pw, 'the password field masks its value').toHaveAttribute('type', 'password');
      try {
        await pw.fill(readFileSync(LF_PASSWORD_FILE, 'utf8').trim());
        await l.getByRole('button', { name: /^Sign in$/ }).click();
        await expect.poll(() => new URL(l.url()).pathname.startsWith('/auth'), { message: 'signed in to Langfuse', timeout: 30000 }).toBe(false);
      } catch (e) {
        await pw.fill('').catch(() => {}); // a failure snapshot must not hold the value
        throw e;
      }
      // the agent's spans are exported when its session closes: reload until the trace shows them
      const span = (name) => l.getByText(name, { exact: true }).first();
      await expect(async () => { await l.goto(traceUrl); for (const n of SPANS) await expect(span(n), `span ${n} on the trace`).toBeVisible({ timeout: 10000 }); }).toPass({ timeout: 240000, intervals: [10000] });
      await mark(l);
      await l.bringToFront();
      const nl = narrator(kase, lines, { page: l, seat: 'langfuse', ...opts });
      await nl.marker();
      await chapterCard(l, nl, { num: 4, title: 'Read its trace', subtitle: 'Langfuse, the call\'s trace' }, { ms: 2400 });
      await nl.point('l-open', l.getByRole('main').or(l.locator('body')).first(), { hold: 1500 });
      const sid = l.getByText(`••••••••${callId.slice(-4)}`).first(); // the session id (the call id), cut by BLUR_IDS
      if (await sid.isVisible()) await nl.point('l-session', sid, { hold: 2000 });
      else console.log('the session id is not on the trace view: the l-session beat is skipped');
      await nl.point('l-agent', span('agent_session'), { hold: 2000 });
      await nl.point('l-eou', span('eou_detection'), { hold: 2000 });
      await nl.show('l-llm', span('llm_node'), async () => { await clearPointer(l); await span('llm_node').click(); }, { actAt: 2500, hold: 1500 });
      await nl.point('l-tool', span('function_tool'), { hold: 2000 });
      const masked = l.getByText(MASKED).first();
      if (await masked.isVisible().catch(() => false)) {
        await kase.shot(l, '05-masked');
        await nl.point('l-masked', masked, { hold: 3000, pad: 4 });
      } else console.log('no masked token in the selected llm_node: the l-masked beat is skipped (README)');
      for (const p of ['C2001', 'C2002', 'C2003']) expect(await l.getByText(p).count(), 'no demo customer id on the trace').toBe(0);
      await kase.shot(l, '06-trace');
      const tail = { title: 'Run it and trace one call', subtitle: 'What this does not show: a first start from a clean machine, renewing certificates, OpenTelemetry and Jaeger (not approved), evals and the red team, the flow CLI, a failing call, the sibling project tenant.', tag: 'Demo data' };
      await card(l, tail, { n: nl, say: ['limits', 'next'], keep: true }); // the video ends on it
      await pause(l, 800);
    });
    if (FIXTURES) await card(s, { title: 'Run it and trace one call', subtitle: 'Dry run: the caller page and Langfuse are live only.', tag: 'Demo data' }, { n: ns, say: ['limits', 'next'], keep: true });
  } finally {
    if (callPage && !saved) await saveCallAudio(callPage, kase.dir).catch(() => {}); // a failed take still keeps its audio
    writeCueLog(kase.dir, log);
  }
});

// several locators as one spotlight target (their bounding box together)
function together(...locs) {
  return {
    scrollIntoViewIfNeeded: () => locs[0].scrollIntoViewIfNeeded(),
    async boundingBox() {
      const bs = (await Promise.all(locs.map((l) => l.boundingBox()))).filter(Boolean);
      const x = Math.min(...bs.map((b) => b.x)), y = Math.min(...bs.map((b) => b.y));
      return { x, y, width: Math.max(...bs.map((b) => b.x + b.width)) - x, height: Math.max(...bs.map((b) => b.y + b.height)) - y };
    },
  };
}
