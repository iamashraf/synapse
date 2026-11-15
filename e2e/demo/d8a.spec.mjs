// D8a Studio flows: list, version, validate (no write), then ONE throwaway draft + publish named demo_d8a_flow (owner-approved writes, logged in writes.json).
import { test, expect, CONSOLE, signIn } from './lib.mjs';
import { writeFileSync } from 'node:fs';

const NAME = 'demo_d8a_flow';
test('D8a studio flows and publish', async ({ kase }) => {
  const steps = [], writes = [];
  const step = async (name, fn) => { try { const d = await fn(); steps.push({ name, pass: true, detail: d ?? '' }); } catch (e) { steps.push({ name, pass: false, detail: String(e.message).split('\n')[0] }); }
    writeFileSync(`${kase.dir}/steps.json`, JSON.stringify(steps, null, 2)); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };
  const { context, page } = await kase.open('admin'); page.setDefaultTimeout(15000);
  const csrf = await signIn(context, 'admin');
  const hdr = { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin };
  let src, graph, draft;
  await step('API GET /api/flows lists flows', async () => {
    const j = await (await context.request.get(`${CONSOLE}/api/flows`)).json();
    const items = j.items.filter((f) => f.versions.length);
    expect(items.length).toBeGreaterThan(0);
    src = items[0];
    return `${j.items.length} flows: ${j.items.map((f) => `${f.name}(${f.versions.length}v)`).join(', ')}`;
  });
  await step('UI /flows renders the flows list', async () => {
    await page.goto(`${CONSOLE}/flows`); await page.waitForLoadState('networkidle');
    await expect(page.getByRole('heading', { name: /call flows/i }).first()).toBeVisible({ timeout: 15000 });
    await page.waitForTimeout(1500); await kase.shot(page, 'flows-list');
  });
  await step('API GET flow version detail + UI builder renders it', async () => {
    const v = src.active ?? src.versions[src.versions.length - 1].version;
    const r = await context.request.get(`${CONSOLE}/api/flows/${src.name}/versions/${v}`);
    expect(r.status()).toBe(200); const j = await r.json(); graph = j.graph;
    await page.goto(`${CONSOLE}/flows/${src.name}?version=${v}`); await page.waitForLoadState('networkidle');
    await expect(page.getByRole('button', { name: /add step/i })).toBeVisible({ timeout: 15000 });
    await page.waitForTimeout(2000); await kase.shot(page, 'builder-existing-flow');
    return `${src.name}@${v}, ${graph.nodes?.length ?? '?'} nodes, graph keys ${Object.keys(graph).join(',')}`;
  });
  await step('API POST /api/flows/validate on that graph (no write)', async () => {
    const r = await context.request.post(`${CONSOLE}/api/flows/validate`, { data: { graph }, headers: hdr });
    expect(r.status()).toBe(200); const j = await r.json(); return `ok=${j.ok} issues=${(j.issues ?? []).length} coverage=${JSON.stringify(j.coverage)}`;
  });
  await step('API POST /api/flows/validate on a broken graph returns errors (no write)', async () => {
    const bad = { ...graph, nodes: (graph.nodes ?? []).slice(0, 1), edges: [] };
    const r = await context.request.post(`${CONSOLE}/api/flows/validate`, { data: { graph: bad }, headers: hdr });
    const j = await r.json(); return `status ${r.status()} ok=${j.ok} issues=${(j.issues ?? []).map((i) => i.code).join(',')}`;
  });
  await step(`WRITE draft ${NAME} (copy of ${'the first flow'} with new name)`, async () => {
    const have = (await (await context.request.get(`${CONSOLE}/api/flows`)).json()).items.find((x) => x.name === NAME);
    if (have) { draft = have.versions[have.versions.length - 1]; return `already exists ${NAME}@${draft.version} state=${draft.state}`; }
    const g = JSON.parse(JSON.stringify(graph)); for (const k of ['flow', 'name']) if (k in g) g[k] = NAME;
    const r = await context.request.post(`${CONSOLE}/api/flows/${NAME}/drafts`, { data: { graph: g, base: null }, headers: hdr });
    const t = await r.text(); if (r.status() === 201) { draft = JSON.parse(t); writes.push({ what: 'POST draft', flow: NAME, version: draft.version, sha256: draft.sha256, copiedFrom: src.name }); }
    expect(r.status(), t.slice(0, 300)).toBe(201); return `201 ${NAME}@${draft.version}`;
  });
  await step('UI publish the draft via the Publish dialog', async () => {
    await page.goto(`${CONSOLE}/flows/${NAME}`); await page.waitForLoadState('networkidle');
    await page.waitForTimeout(2000); await kase.shot(page, 'draft-before-publish');
    await page.getByRole('button', { name: /^Publish v?\d/i }).first().click();
    const dlg = page.getByRole('dialog').or(page.getByRole('alertdialog')); await expect(dlg.first()).toBeVisible();
    await kase.shot(page, 'publish-confirm');
    await dlg.first().getByRole('button', { name: /^Publish/ }).click();
    writes.push({ what: 'POST publish clicked', flow: NAME, version: draft.version });
    await page.waitForTimeout(3000); await kase.shot(page, 'publish-result');
    const r = await (await context.request.get(`${CONSOLE}/api/flows`)).json();
    const f = r.items.find((x) => x.name === NAME); expect(f?.active, `active after publish: ${JSON.stringify(f)}`).toBe(draft.version);
    return `${NAME} active=${f.active}`;
  });
  writeFileSync(`${kase.dir}/steps.json`, JSON.stringify(steps, null, 2));
  writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2));
  console.log(JSON.stringify(steps, null, 2));
});
