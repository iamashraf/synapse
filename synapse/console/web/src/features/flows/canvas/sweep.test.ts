import { describe, expect, it } from 'vitest';
import { fixtureCatalogue } from '@/api/fixtures/data';
import { allRealFlows } from '@/api/fixtures/allRealFlows';
import { layoutFlow, NODE_H, NODE_W } from './model';
import { sceneOf } from './routes';
import { toolsPlace, toolsSpots } from './toolbar';

/** The straight H and V segments of a route path, tagged with their bundle. */
const segs = (path: string, id: string) => {
  const out: { id: string; h: boolean; a: number; b: number; at: number }[] = [];
  let x = 0; let y = 0;
  for (const [, cmd, args = ''] of path.matchAll(/([MLHVQC])([^MLHVQC]*)/g)) {
    const n = args.trim().split(/[\s,]+/).map(Number);
    const v = (i: number) => n[i] ?? NaN;
    if (cmd === 'H') { out.push({ id, h: true, a: Math.min(x, v(0)), b: Math.max(x, v(0)), at: y }); x = v(0); }
    else if (cmd === 'V') { out.push({ id, h: false, a: Math.min(y, v(0)), b: Math.max(y, v(0)), at: x }); y = v(0); }
    else { x = v(n.length - 2); y = v(n.length - 1); }
  }
  return out;
};

/** Pairs of lines of different source steps that run side by side closer than `gap` px over more than 4 px, away from the cards they join. */
export function tooClose(path: Map<string, string>, cards: Record<string, { x: number; y: number }>, gap: number): string[] {
  const all = [...path].flatMap(([id, p]) => segs(p, id));
  const found: string[] = [];
  all.forEach((s, i) => {
    for (const t of all.slice(i + 1)) {
      // Lines from one step may share a channel (one port, one lane); lines of different steps keep apart.
      if (s.id === t.id || s.id.split('>')[0] === t.id.split('>')[0] || s.h !== t.h || Math.abs(s.at - t.at) >= gap) continue;
      const run = Math.min(s.b, t.b) - Math.max(s.a, t.a);
      if (run <= 4) continue;
      // two lines that leave or enter the same card side share its port column: only a run of the span clear of every card counts
      const inCard = Object.values(cards).some((c) => (s.h ? s.at >= c.y - 2 && s.at <= c.y + NODE_H + 2 && Math.max(s.a, t.a) < c.x + NODE_W + 2 && Math.min(s.b, t.b) > c.x - 2 : false));
      if (!inCard) found.push(`${s.id} / ${t.id} ${s.h ? 'horizontal' : 'vertical'} ${String(Math.abs(s.at - t.at))} px apart over ${String(Math.round(run))} px`);
    }
  });
  return found;
}

describe('real flows sweep: every committed version', () => {
  for (const [name, graph] of Object.entries(allRealFlows)) {
    it(`${name}: lines of different connections keep 10 px apart, none runs on another`, () => {
      const l = layoutFlow(graph, fixtureCatalogue);
      const s = sceneOf(graph, l.positions, fixtureCatalogue);
      const paths = new Map(s.routes.map((r) => [r.bundle.id, r.path]));
      expect(tooClose(paths, l.positions, 10)).toEqual([]);
    });
  }
});

describe('layout does not depend on the order of the edges', () => {
  for (const [name, graph] of Object.entries(allRealFlows)) {
    it(`${name}: reversed or rotated edges give the same positions`, () => {
      const base = layoutFlow(graph, fixtureCatalogue).positions;
      const reversed = layoutFlow({ ...graph, edges: [...graph.edges].reverse() }, fixtureCatalogue).positions;
      const rotated = layoutFlow({ ...graph, edges: [...graph.edges.slice(3), ...graph.edges.slice(0, 3)] }, fixtureCatalogue).positions;
      expect(reversed).toEqual(base);
      expect(rotated).toEqual(base);
      // the lines too: every connection takes the same path
      const paths = (g: typeof graph, at: typeof base) => Object.fromEntries(sceneOf(g, at, fixtureCatalogue).routes.map((r) => [r.bundle.id, r.path]));
      const shuffled = { ...graph, edges: [...graph.edges.slice(3), ...graph.edges.slice(0, 3)].reverse() };
      expect(paths(shuffled, base)).toEqual(paths(graph, base));
    });
  }
});

describe('a step with more outcomes than the server allows (13 and more) still lays out and draws', () => {
  it('keeps every position and path finite and every chip and stub in the scene bounds', () => {
    const ids = Array.from({ length: 16 }, (_, i) => `s${String(i)}`);
    const graph = {
      schema: 1, flow: 'wide', description: '', start: 's0',
      nodes: ids.map((id) => ({ id, type: 'end' })),
      edges: ids.slice(1).flatMap((to, i) => [{ from: 's0', event: `ev${String(i)}`, to }, { from: to, event: 'back', to: 's0' }]),
    };
    const l = layoutFlow(graph, fixtureCatalogue);
    const s = sceneOf(graph, l.positions, fixtureCatalogue);
    expect(Object.values(l.positions).every((p) => Number.isFinite(p.x) && Number.isFinite(p.y))).toBe(true);
    expect(s.routes.every((r) => !r.path.includes('NaN') && Number.isFinite(r.chip.x))).toBe(true);
    expect(s.stubs.every((st) => Number.isFinite(st.box.w) && st.box.w >= 0 && st.curves.every((c) => !c.includes('NaN')))).toBe(true);
    const b = s.bounds;
    for (const st of s.stubs) expect(st.box.x >= b.x - 0.01 && st.box.x + st.box.w <= b.x + b.w + 0.01).toBe(true);
  });
});

describe('a line down a column does not run through a card in between (editor can build it by dragging)', () => {
  const graph = {
    schema: 1, flow: 'col', description: '', start: 'a',
    nodes: [{ id: 'a', type: 'end' }, { id: 'b', type: 'end' }, { id: 'c', type: 'end' }],
    edges: [{ from: 'a', event: 'x', to: 'c' }, { from: 'a', event: 'y', to: 'b' }],
  };
  // B in the same column, then B and C a few px off it
  for (const [label, bx, cx] of [['same column', 0, 0], ['B 4 px right', 4, 0], ['B 30 px left', -30, 0], ['B 4 px right, C 6 px left', 4, -6]] as const) {
    it(`routes A to C around B: ${label}`, () => {
      const at = { a: { x: 0, y: 0 }, b: { x: bx, y: 150 }, c: { x: cx, y: 300 } };
      const s = sceneOf(graph, at, fixtureCatalogue);
      const route = s.routes.find((r) => r.bundle.to === 'c');
      expect(route).toBeDefined();
      const b = { x: bx, y: 150, w: NODE_W, h: NODE_H };
      for (const seg of segs(route?.path ?? '', 'r')) {
        const box = seg.h ? { x: seg.a, y: seg.at, w: seg.b - seg.a, h: 0 } : { x: seg.at, y: seg.a, w: 0, h: seg.b - seg.a };
        const through = box.x <= b.x + b.w && b.x <= box.x + box.w && box.y <= b.y + b.h && b.y <= box.y + box.h;
        expect(through, `${JSON.stringify(box)} crosses B`).toBe(false);
      }
    });
  }
});

describe('the selected step toolbar finds a free spot in every real flow version when one exists', () => {
  /** Steps where no spot at all is free (every tried position covers a card, a chip or a stub label). The sweep finds none in the 22 committed versions; a new one is listed here on purpose. */
  const NO_FREE_SPOT: string[] = [];
  const found: string[] = [];
  for (const [name, graph] of Object.entries(allRealFlows)) {
    it(`${name}: the chosen spot is free whenever any spot is`, () => {
      const l = layoutFlow(graph, fixtureCatalogue);
      const s = sceneOf(graph, l.positions, fixtureCatalogue);
      const nodes = Object.entries(l.positions).map(([id, p]) => ({ id, x: p.x, y: p.y }));
      const attached = new Set(s.attachments.map((a) => a.step));
      for (const n of nodes) {
        const spots = toolsSpots(n, s, nodes, attached.has(n.id));
        const chosen = toolsPlace(n, s, nodes, attached.has(n.id));
        if (spots.some((p) => p.covers === 0)) expect(chosen.covers, `${name}/${n.id}`).toBe(0);
        else found.push(`${name}/${n.id}`);
      }
    });
  }
  it('has a free spot for every step of every committed version (the list of exceptions is empty)', () => {
    expect(found.sort()).toEqual([...NO_FREE_SPOT].sort());
  });
});

describe('when no spot is free the toolbar says so', () => {
  it('reports covers > 0 for a step boxed in on every side', () => {
    // A column of five cards 4 px apart: above and below every spot overlaps a neighbour.
    const nodes = Array.from({ length: 5 }, (_, i) => ({ id: `n${String(i)}`, x: 0, y: i * 64 }));
    const graph = { schema: 1, flow: 'tight', description: '', start: 'n0', nodes: nodes.map((n) => ({ id: n.id, type: 'end' })), edges: [] };
    const scene = sceneOf(graph, Object.fromEntries(nodes.map((n) => [n.id, { x: n.x, y: n.y }])), fixtureCatalogue);
    const middle = nodes[2];
    if (!middle) throw new Error('no node');
    const spots = toolsSpots(middle, scene, nodes, false);
    expect(spots.every((p) => p.covers > 0)).toBe(true);
    expect(toolsPlace(middle, scene, nodes, false).covers).toBeGreaterThan(0);
  });
});

describe('the toolbar avoids another step\'s attachment row (a layout after a drag, not a tidy one)', () => {
  it('moves off the AI tool circles of the step above it', () => {
    const graph = {
      schema: 1, flow: 'drag', description: '', start: 'a',
      nodes: [{ id: 'a', type: 'agent', agent: 'lost_card', tools: ['list_cards', 'request_freeze', 'recall_memory'] }, { id: 'b', type: 'end' }],
      edges: [{ from: 'a', event: 'done', to: 'b' }],
    };
    // b dragged right under a's circles
    const at = { a: { x: 0, y: 0 }, b: { x: 0, y: NODE_H + 70 } };
    const s = sceneOf(graph, at, fixtureCatalogue);
    const nodes = Object.entries(at).map(([id, p]) => ({ id, ...p }));
    const rows = s.attachments.filter((x) => x.step === 'a').map((x) => ({ x: x.cx - 22, y: NODE_H, w: 44, h: 97 }));
    expect(rows.length).toBeGreaterThan(0);
    const chosen = toolsPlace({ id: 'b', ...at.b }, s, nodes, false);
    const hits = rows.filter((r) => chosen.box.x < r.x + r.w && r.x < chosen.box.x + chosen.box.w && chosen.box.y < r.y + r.h && r.y < chosen.box.y + chosen.box.h);
    expect(hits).toEqual([]);
    expect(chosen.covers).toBe(0);
  });
});
