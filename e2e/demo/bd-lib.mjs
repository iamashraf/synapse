// Shared by the build demos (BD02 to BD13): the DEMO_CONFIRM guard, a narrated admin seat, and seeding of throwaway flows through the console API.
// Seeding is append-only (every write is a new version) and goes through flows-lib's write log, so flows/ is backed up before the first write.
import { userInfo } from 'node:os';
import { expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { demoTag } from './ui.mjs';
import { sameShape } from './flows-graph.mjs';
import { getFlow, getVersion } from './flows-lib.mjs';

export const guardConfirm = (what) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error(`refused: ${what}. Set DEMO_CONFIRM=1.`);
};

// Flows and lines made from the owner's shell carry their OS login on screen: personal data, blurred before it is drawn (element.style: the CSP blocks <style>).
export const BLUR_OWNER = `new MutationObserver(() => { for (const el of document.querySelectorAll('body *')) if (!el.style?.filter && [...el.childNodes].some((c) => c.nodeType === 3 && c.data.includes(${JSON.stringify(userInfo().username)}))) { el.style.display = 'inline-block'; el.style.filter = 'blur(7px)'; } }).observe(document, { childList: true, subtree: true, characterData: true });`;

// One narrated seat: signs in, opens `path`, puts the Demo data tag on. Returns { context, page, n, csrf }. The marker is the caller's to flash.
export async function openAs(kase, id, role, path, { label = 'admin' } = {}) {
  const { context, page } = await kase.open(label, { initScript: BLUR_OWNER });
  page.setDefaultTimeout(30000); // no action may hang past the run's alarm
  const n = narrator(kase, loadLines(id), { page, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  const csrf = await signIn(context, role);
  await page.goto(`${CONSOLE}${path}`);
  await useRole(page, role);
  await demoTag(page);
  return { context, page, n, csrf };
}

// Loads `path` again (after a seed, so the page lists what was seeded) and puts the Demo data tag back.
export async function reload(page, path) {
  await page.goto(`${CONSOLE}${path}`);
  await demoTag(page);
}

const nodeAgent = (id, agent, tools) => ({ id, type: 'agent', agent, tools, max_turns: 200, timeout_s: 1800 });
const edge = (from, event, to, line) => ({ from, event, to, ...(line ? { line } : {}) });
export { nodeAgent as agentNode, edge };

// A throwaway flow graph: one AI step `help` (general_help) and an end step. `more` adds nodes and replaces edges for the variants.
export function throwaway(flow, description, { nodes = [], edges, help = {} } = {}) {
  return {
    schema: 1, flow, start: 'help', description,
    nodes: [{ ...nodeAgent('help', 'general_help', ['search_knowledge']), ...help }, ...nodes, { id: 'bye', type: 'end' }],
    edges: edges ?? [edge('help', 'timeout', 'bye'), edge('help', 'max_turns', 'bye')],
  };
}

const num = (v) => Number(v.slice(1));
const byNumber = (flow) => [...flow.versions].sort((a, b) => num(a.version) - num(b.version));

// Makes the newest versions of `steps[0].graph.flow` match `steps` (oldest first) in shape and, when given, state. When they already do, nothing is written.
// Otherwise every step is saved as a new draft on top of the newest version (the flow is created when missing). With `publish: true` on a step, that version is
// published right after it is saved (the gate runs; the previous published version is retired). Returns the versions of the ladder, oldest first.
// `W` is flows-lib's writes(dir): W.guard() backs up flows/ first. A fixture run writes nothing and returns [].
export async function ensureLadder(a, W, steps) {
  if (FIXTURES) return [];
  const name = steps[0].graph.flow;
  const stateOk = (v, want) => want === undefined || v.state === want;
  let flow = await getFlow(a, name);
  if (flow) {
    const tail = byNumber(flow).slice(-steps.length);
    if (tail.length === steps.length) {
      let same = true;
      for (const [i, s] of steps.entries()) same &&= stateOk(tail[i], s.state) && sameShape((await getVersion(a, tail[i].version, name)).graph, s.graph);
      if (same) return tail;
    }
  }
  W.guard();
  for (const s of steps) {
    flow = await getFlow(a, name);
    const top = flow ? byNumber(flow).at(-1) : null;
    const base = top ? { version: top.version, sha256: top.sha256 } : null;
    if (!top) {
      const check = await a.post('/api/flows/validate', { graph: s.graph });
      expect(check.json?.ok, `${name} must validate: ${JSON.stringify(check.json?.issues)}`).toBe(true);
    }
    const r = await a.post(`/api/flows/${name}/drafts`, { graph: s.graph, base });
    W.add({ what: 'POST draft', flow: name, base: base?.version ?? null, status: r.status, version: r.json?.version });
    expect(r.status, `draft of ${name}: ${JSON.stringify(r.json)?.slice(0, 300)}`).toBe(201);
    if (s.publish) {
      const p = await a.post(`/api/flows/${name}/versions/${r.json.version}/publish`, { sha256: r.json.sha256 });
      W.add({ what: 'POST publish', flow: name, version: r.json.version, status: p.status });
      expect(p.status, `publish ${name} ${r.json.version}: ${JSON.stringify(p.json)?.slice(0, 300)}`).toBe(200);
    }
  }
  return byNumber(await getFlow(a, name)).slice(-steps.length);
}
