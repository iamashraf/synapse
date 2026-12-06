// Demo canary-then-live-tool: narrated, one seat (demo-admin-sup). A connector tool moves draft -> approved -> canary -> active on the Tools page. In the canary
// the allow-list names one call: that caller's lookup works, an unlisted caller is not offered the tool (no tools.call row), and after Activate the same unlisted
// caller's lookup works. The evidence is the tool's own audit trail. Storyboard: demos/canary-then-live-tool/README.md. Written against the current console
// (features/tools: ToolsScreen, ToolDetail) and workers/connector_tools.py, not run live.
// The two callers are anonymous chats in their own windows (not muxed, not narrated): opened and greeted BEFORE the marker so their call ids are known, and asked
// on cue. Their model replies cost credit (about 4 turns). No customer is used or verified: the connector's min_tier is unverified.
// SEEDS (API, off camera): the tool, as a draft on the registered connector demo_crm, named bd_lookup_<letter> (the first free letter a, b, ...; a retake needs a new tool).
// Then a new published version of the main line's flow whose start (front) step lists the tool, with the main line bound to it: a connector tool is offered and
// allowed only on a flow step that lists it. flows/ is backed up first (DEMO_FLOWS_DIR); the line is bound back to its old version at the end.
// A KILLED run skips that: main stays bound to the version that lists the tool, so every main call is offered it. The take's writes.json names the old
// version ("bound to it (was vNNN)"); bind it back on the console Lines page, or POST /api/lines/main/bind {flow, version, expected}.
// LEAVES an ACTIVE tool for good (there is no move back and no delete): record this demo last in a cycle. Refuses without DEMO_CONFIRM=1, and while any call is live.
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_FLOWS_DIR=/abs/path/to/live/flows npx playwright test -c demo/playwright.config.mjs --headed demo/canary-then-live-tool.spec.mjs
import { mkdirSync, writeFileSync } from 'node:fs';
import { test, expect, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { clearPointer } from './ui.mjs';
import { guardConfirm, openAs } from './bd-lib.mjs';
import { api, getFlow, getLine, newest, restoreLine, writes } from './flows-lib.mjs';

const ID = 'canary-then-live-tool';
const CONNECTOR = 'demo_crm'; // deploy/demo-connectors.json: GET /branch/{code}, min_tier unverified
const LINE = 'main'; // the customer page's default line: both chats land on it
const ASK = (name) => `Please use the ${name} tool to look up branch code ABC and tell me what it says.`;

test(`${ID} a connector tool goes canary, then active, and each call is on the record`, async ({ kase }) => {
  test.skip(FIXTURES, 'live only: needs the demo connector and two real chats');
  test.setTimeout(15 * 60 * 1000);
  guardConfirm('this creates a tool that ends ACTIVE for good and spends model credit on two chats');
  const { context, page, n, csrf } = await openAs(kase, ID, 'demo-admin-sup', '/tools');
  const writes = [];
  const logWrite = (what) => { writes.push({ at: new Date().toISOString(), what }); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };
  const headers = { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin };
  const get = async (path) => (await context.request.get(`${CONSOLE}/api${path}`)).json();
  const chats = [];
  const a = api(context, csrf);
  mkdirSync(`${kase.dir}/flow-seed`, { recursive: true });
  const W = writes(`${kase.dir}/flow-seed`); // its own writes.json and flows-backup, apart from this spec's write log
  let line0 = null;
  try {
    // off camera: nothing may be live, the tool is made, two chats are greeted and their call ids read
    expect((await get('/calls?state=live')).items, 'no call is live: the take must find its own two chats').toHaveLength(0);
    const taken = new Set((await get('/tools')).items.map((t) => t.name));
    const k = [...'abcdefghijklmnopqrstuvwxyz'].find((x) => !taken.has(`bd_lookup_${x}`)); // tool names take no digits
    if (!k) throw new Error('every bd_lookup_<letter> name is taken');
    const NAME = `bd_lookup_${k}`, TITLE = `Branch lookup demo ${k}`;
    const made = await context.request.post(`${CONSOLE}/api/tools`, { headers, data: { name: NAME, title: TITLE, connector: CONNECTOR } });
    if (made.status() === 403) throw new Error(`refused: ${CONNECTOR} is not registered. The owner installs deploy/demo-connectors.json first (README prerequisites).`);
    expect(made.status(), 'create the tool').toBe(201);
    logWrite(`create tool ${NAME} on ${CONNECTOR} (draft)`);

    // the line's flow, again with the start step listing the tool: published and bound, so both chats are on a step that lists it
    line0 = await getLine(a, LINE);
    expect(line0, `line ${LINE} is bound`).toBeTruthy();
    const cur = (await a.get(`/api/flows/${line0.flow}/versions/${line0.version}`)).json.graph;
    const front = cur.nodes.find((s) => s.id === cur.start);
    expect(front?.type, `${line0.flow} ${line0.version} starts on an agent step`).toBe('agent');
    const graph = { ...cur, nodes: cur.nodes.map((s) => (s === front ? { ...s, tools: [...(s.tools ?? []), NAME] } : s)) };
    const top = newest(await getFlow(a, line0.flow));
    W.guard();
    const draft = await a.post(`/api/flows/${line0.flow}/drafts`, { graph, base: { version: top.version, sha256: top.sha256 } });
    W.add({ what: 'POST draft', flow: line0.flow, base: top.version, status: draft.status, version: draft.json?.version });
    expect(draft.status, `draft of ${line0.flow}: ${JSON.stringify(draft.json)?.slice(0, 300)}`).toBe(201);
    const pub = await a.post(`/api/flows/${line0.flow}/versions/${draft.json.version}/publish`, { sha256: draft.json.sha256 });
    W.add({ what: 'POST publish', flow: line0.flow, version: draft.json.version, status: pub.status });
    expect(pub.status, `publish ${line0.flow} ${draft.json.version}: ${JSON.stringify(pub.json)?.slice(0, 300)}`).toBe(200);
    const bound = await a.post(`/api/lines/${LINE}/bind`, { flow: line0.flow, version: draft.json.version, expected: { flow: line0.flow, version: line0.version } });
    W.add({ what: 'POST bind', line: LINE, to: draft.json.version, status: bound.status });
    expect(bound.status, `bind ${LINE} to ${line0.flow} ${draft.json.version}`).toBe(200);
    logWrite(`${line0.flow} ${draft.json.version}: step ${front.id} lists ${NAME}; published; line ${LINE} bound to it (was ${line0.version})`);

    const bots = (p) => p.locator('.msg.bot .b'), typing = (p) => p.locator('.typing');
    const reply = async (p, before) => { // a new agent message, typing dots gone
      await expect.poll(async () => (await bots(p).count()) > before && (await typing(p).count()) === 0, { timeout: 180000, intervals: [500] }).toBe(true);
    };
    const say = async (p, text) => { const before = await bots(p).count(); await p.locator('#msg').fill(text); await p.keyboard.press('Enter'); await reply(p, before); };
    const ids = [];
    for (const label of ['caller-a', 'caller-b']) {
      const { page: p } = await kase.open(label);
      chats.push(p);
      await p.goto(CALLER);
      const tab = p.getByRole('tab', { name: 'Chat with us' });
      if (await tab.count()) await tab.click();
      await expect(p.locator('#msg')).toBeVisible({ timeout: 30000 });
      logWrite(`${label}: a chat opened and greeted (model call)`);
      await say(p, 'Hello');
      const live = (await get('/calls?state=live')).items.filter((c) => !ids.includes(c.id));
      expect(live, `${label} is the one new live call`).toHaveLength(1);
      ids.push(live[0].id);
    }
    const [idA] = ids;
    const trail = (name) => get(`/tools/${name}/audit`).then((r) => r.items ?? []);
    const waitRow = (re, count) => expect.poll(async () => (await trail(NAME)).filter((r) => r.action === 'tools.call' && re.test(`${r.outcome} ${r.reason}`)).length, { timeout: 180000, intervals: [2000], message: `a tools.call row ${re}` }).toBeGreaterThanOrEqual(count);

    await page.goto(`${CONSOLE}/tools`);
    const row = page.getByRole('row').filter({ hasText: TITLE });
    await expect(row).toBeVisible({ timeout: 30000 });
    await n.marker();
    const move = async (verb, label) => { // the row's button, then the dialog's confirm: the two have the same name
      await row.getByRole('button', { name: `${label} ${TITLE}` }).click();
      await page.getByRole('dialog').getByRole('button', { name: `${label} ${TITLE}` }).click();
      await expect(page.getByText(`${TITLE} is now ${verb}.`)).toBeVisible({ timeout: 20000 });
    };
    const details = page.getByRole('region', { name: `${TITLE} details` });
    const open = async () => { await row.getByRole('button', { name: `Details ${TITLE}` }).click(); await expect(details).toBeVisible(); };
    const reopen = async () => { await details.getByRole('button', { name: 'Close details' }).click(); await open(); };
    const auditRows = () => details.getByRole('table', { name: `Audit trail for ${TITLE}` }).getByRole('row');

    await n.point('title', row, { hold: 600 });
    await expect(row.getByText('Draft', { exact: true })).toBeVisible();
    await n.point('draft', row.getByText('Draft', { exact: true }), { hold: 1200 });
    await n.show('approve', row.getByRole('button', { name: `Approve ${TITLE}` }), async () => { await clearPointer(page); await move('Approved', 'Approve'); }, { actAt: 1200 });
    await n.show('canary', row.getByRole('button', { name: `Start canary ${TITLE}` }), async () => { await clearPointer(page); await move('Canary', 'Start canary'); }, { actAt: 1800 });

    await open();
    const share = details.getByLabel('Share of calls (percent)');
    await expect(share).toHaveValue('0');
    await n.show('list', details.getByLabel('Allowed call ids'), async () => {
      await details.getByLabel('Allowed call ids').fill(idA);
      await details.getByRole('button', { name: 'Save allow-list' }).click();
      await page.getByRole('dialog').getByRole('button', { name: `Save allow-list for ${TITLE}` }).click();
      await expect(page.getByText(`Allow-list for ${TITLE} saved.`)).toBeVisible({ timeout: 20000 });
    }, { actAt: 1500, hold: 1200 });
    logWrite(`${NAME}: canary share 0, one call id listed`);

    const [callA, callB] = chats;
    const sawRows = (text) => auditRows().filter({ hasText: text });
    const table = () => details.getByRole('table', { name: `Audit trail for ${TITLE}` });
    // the details panel may keep the trail it fetched when it opened: close and open it again until the row is there (at most 6 tries)
    const refresh = async (text, count = 1) => {
      for (let i = 0; i < 6; i += 1) { await reopen(); if ((await sawRows(text).count()) >= count) return; await page.waitForTimeout(3000); }
      await expect(sawRows(text).nth(count - 1), `an audit row with ${text}`).toBeVisible();
    };
    await n.show('ask-a', details.getByLabel('Allowed call ids'), async () => { await say(callA, ASK(NAME)); await waitRow(/success tool_ok/, 1); }, { actAt: 600, hold: 300 });
    await refresh('tool_ok');
    await n.point('row-a', sawRows('tool_ok').first(), { hold: 1500 });

    await n.show('ask-b', table(), async () => { await say(callB, ASK(NAME)); }, { actAt: 600, hold: 300 });
    // the canary tool is not offered to a call that is not listed, so there is no tools.call row for it (not a refusal row)
    expect((await trail(NAME)).filter((r) => r.action === 'tools.call'), 'no tools.call row for call B').toHaveLength(1);
    await reopen();
    await expect(sawRows('tools.call'), 'still one tools.call row: the listed call').toHaveCount(1);
    await n.point('row-b', table(), { hold: 1800 });

    await n.show('activate', row.getByRole('button', { name: `Activate ${TITLE}` }), async () => { await clearPointer(page); await move('Active', 'Activate'); }, { actAt: 1500 });
    await n.show('ask-b2', table(), async () => { await say(callB, ASK(NAME)); await waitRow(/success tool_ok/, 2); }, { actAt: 600, hold: 300 });
    await refresh('tool_ok', 2);
    await n.point('row-b2', sawRows('tool_ok').first(), { hold: 1500 });
    await expect(row.getByText('Active', { exact: true })).toBeVisible();
    await n.point('close', row, { hold: 800 });
  } finally {
    n.write();
    for (const p of chats) {
      await p.getByRole('button', { name: 'End chat', exact: true }).first().click({ timeout: 3000 }).catch(() => {});
      await p.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click({ timeout: 3000 }).catch(() => {});
    }
    if (line0) await restoreLine(a, W, LINE, line0); // after the chats end: the line goes back, and no later call is offered the tool
  }
});
