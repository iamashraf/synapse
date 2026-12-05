// Shared by the flow demos 04-13: the console API with the CSRF token, the write log, the flows/ backup, seeding of demo_studio_flow, and a few editor clicks.
// Not part of the shared kit. Seeding writes through the console API only (append-only: every write is a new version) and logs each write to writes.json.
import { cpSync, existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { expect, CONSOLE, FIXTURES, pickOption } from './lib.mjs';
import { FLOW, STARTER, sameShape } from './flows-graph.mjs';

export { FLOW };
// A fixture dry run has no demo_studio_flow: it drives the fixture lost_card_line (v005 is a Draft), whose front and lost_card steps stand in for help and card.
export const DEMO_FLOW = FIXTURES ? 'lost_card_line' : FLOW;
export const sid = (id) => (FIXTURES ? ({ help: 'front', card: 'lost_card' }[id] ?? id) : id);
// The live stack writes the flows/ of the main checkout, not of a worktree: DEMO_FLOWS_DIR must point at it. There is no default, because <worktree>/flows is a stale copy.
export const FLOWS_DIR = process.env.DEMO_FLOWS_DIR;

// api(context, csrf): get/post with the session of that browser context. The token stays in memory.
export function api(context, csrf) {
  const headers = { 'x-csrf-token': csrf ?? '', origin: new URL(CONSOLE).origin };
  const read = async (r) => ({ status: r.status(), json: await r.json().catch(() => null) });
  return {
    get: async (path) => read(await context.request.get(`${CONSOLE}${path}`)),
    post: async (path, data) => read(await context.request.post(`${CONSOLE}${path}`, { data, headers })),
  };
}

// writes(dir): the write log of one take. guard() backs up flows/ once, before the first write, and refuses when it cannot.
export function writes(dir) {
  const log = [];
  let backedUp = false;
  const save = () => writeFileSync(`${dir}/writes.json`, JSON.stringify(log, null, 2));
  save();
  return {
    log,
    guard() {
      if (backedUp || FIXTURES) return;
      if (!FLOWS_DIR || !existsSync(`${FLOWS_DIR}/registry.json`)) throw new Error(`refused: no flows/registry.json in ${FLOWS_DIR}. Set DEMO_FLOWS_DIR to the live stack's flows/ folder.`);
      mkdirSync(dir, { recursive: true });
      cpSync(FLOWS_DIR, `${dir}/flows-backup`, { recursive: true });
      backedUp = true;
    },
    add(entry) { log.push({ at: new Date().toISOString(), ...entry }); save(); },
  };
}

export const newest = (flow) => [...flow.versions].sort((a, b) => Number(b.version.slice(1)) - Number(a.version.slice(1)))[0];
export const getFlow = async (a, name = FLOW) => (await a.get('/api/flows')).json.items.find((f) => f.name === name);
export const getVersion = async (a, version, name = FLOW) => {
  const r = await a.get(`/api/flows/${name}/versions/${version}`);
  expect(r.status, `GET ${name} ${version}`).toBe(200);
  return r.json;
};

async function postDraft(a, W, graph, base, why) {
  W.guard();
  const r = await a.post(`/api/flows/${graph.flow}/drafts`, { graph, base });
  W.add({ what: 'POST draft', flow: graph.flow, why, base: base?.version ?? null, status: r.status, version: r.json?.version });
  expect(r.status, `draft ${why}: ${JSON.stringify(r.json)?.slice(0, 300)}`).toBe(201);
  return r.json;
}

// Makes the newest version of `graph.flow` (default: demo_studio_flow) have the shape of `graph` (default: the starter). It writes a version only when needed:
// the flow is missing (base null) or the newest version differs (a draft on top of it). Returns the newest version info. Does nothing in a fixture run.
export async function ensureShape(a, W, graph = STARTER) {
  if (FIXTURES) return null;
  const name = graph.flow;
  const flow = await getFlow(a, name);
  if (!flow) {
    const check = await a.post('/api/flows/validate', { graph });
    expect(check.json?.ok, `the starter must validate: ${JSON.stringify(check.json?.issues)}`).toBe(true);
    await postDraft(a, W, graph, null, 'starter');
  } else {
    const top = newest(flow);
    if (!sameShape((await getVersion(a, top.version, name)).graph, graph)) await postDraft(a, W, graph, { version: top.version, sha256: top.sha256 }, 'back to the starter');
  }
  return newest(await getFlow(a, name));
}

// Makes the newest version a Draft: the same content again as a new version when the newest is published, retired or rejected. Seeds the starter first when the flow is missing.
export async function ensureCandidate(a, W) {
  if (FIXTURES) return null;
  const flow = await getFlow(a);
  let top = flow ? newest(flow) : await ensureShape(a, W);
  if (top.state !== 'candidate') {
    await postDraft(a, W, (await getVersion(a, top.version)).graph, { version: top.version, sha256: top.sha256 }, 'a draft to publish or reject');
    top = newest(await getFlow(a));
  }
  expect(top.state).toBe('candidate');
  return top;
}

// In-app clicks (no page.goto after the first load, so the recording stays in one page).
export const nav = (page, name) => page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: new RegExp(`^${name}`) }).click(); // labels: Flows, Lines, Caller simulator, Live wall
export async function openLatest(page, name = DEMO_FLOW) {
  await page.getByRole('button', { name: `Show versions of ${name}` }).click();
  const history = page.getByRole('table', { name: `Versions of ${name}` });
  await expect(history).toBeVisible();
  await history.getByRole('link', { name: new RegExp(`^Open ${name} v\\d+$`) }).first().click(); // newest first
  await expect(page.getByRole('button', { name: 'Add step' })).toBeVisible();
}
// Select a step by clicking its card on the canvas; the dock then shows its settings.
export async function selectStep(page, id) {
  await page.getByRole('group', { name: 'Flow canvas' }).getByRole('button', { name: new RegExp(`^${id}, `) }).click();
  await expect(inspector(page).getByRole('paragraph').filter({ hasText: new RegExp(`^${id}$`) })).toBeVisible();
}
// The dock's two tabs: Parameters (the step's fields) and Connections (one row per outcome, Add connection, Comes from).
export const stepTab = (page, name) => inspector(page).getByRole('tablist', { name: 'Step panel' }).getByRole('tab', { name, exact: true }).click();
// One outcome row on the Connections tab, named "<event> to <target>".
export const connection = (page, event, to) => inspector(page).getByRole('group', { name: `${event} to ${to}`, exact: true });
export const inspector = (page) => page.getByRole('complementary', { name: 'Step settings' });
// A step field by its friendly label. Not getByLabel: the label also holds the raw key (aria-hidden), e.g. "Opening line" + "entry_line".
export const field = (page, name) => inspector(page).getByRole('combobox', { name, exact: true }).or(inspector(page).getByRole('textbox', { name, exact: true }));
// The live check's pill in the editor bar (scoped: a caption may say the same words).
export const noProblems = (page) => page.getByRole('toolbar', { name: 'Flow' }).getByText('No problems', { exact: true });
export const saveButton = (page) => page.getByRole('button', { name: 'Save draft' });
// Press Save draft (it stays aria-disabled until there is a change and no errors) and wait for the toast.
export async function saveDraft(page) {
  await expect(saveButton(page)).not.toHaveAttribute('aria-disabled', 'true', { timeout: 15000 });
  await saveButton(page).click();
  await expect(page.getByText('Draft saved.')).toBeVisible({ timeout: 20000 });
}

// The live lines, and a restore by API with `expected` and the token. Asserts against GET /api/lines.
export const getLine = async (a, id) => (await a.get('/api/lines')).json.items.find((l) => l.id === id);
export async function restoreLine(a, W, id, orig) {
  const now = await getLine(a, id);
  if (now.flow === orig.flow && now.version === orig.version) return;
  const r = await a.post(`/api/lines/${id}/bind`, { flow: orig.flow, version: orig.version, expected: { flow: now.flow, version: now.version } });
  W.add({ what: 'POST bind (restore)', line: id, to: orig, status: r.status });
  const back = await getLine(a, id);
  expect(`${back.flow}@${back.version}`, 'the line is back where it was').toBe(`${orig.flow}@${orig.version}`);
}
// Open a phone number's Change dialog and pick a flow and version. Returns the dialog and its confirm button (`confirm`: Switch to / Roll back to).
export async function changeLine(page, label, flow, version, confirm, opts) { // opts: { dwell } for pickOption
  await page.getByRole('button', { name: `Change the version that ${label} runs` }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  if ((await dialog.getByLabel('Flow').innerText()).trim() !== flow) await pickOption(page, dialog.getByLabel('Flow'), flow, opts); // the trigger shows the flow name (its option label)
  await pickOption(page, dialog.getByLabel('Version'), version, opts);
  return { dialog, confirm: dialog.getByRole('button', { name: confirm }) };
}
