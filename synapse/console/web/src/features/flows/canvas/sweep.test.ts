import { describe, expect, it } from 'vitest';
import { fixtureCatalogue } from '@/api/fixtures/data';
import { allRealFlows } from '@/api/fixtures/allRealFlows';
import { layoutFlow, NODE_H, NODE_W } from './model';
import { sceneOf } from './routes';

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

/** Pairs of lines of different bundles that run side by side closer than `gap` px over more than 4 px, away from the cards they join. */
export function tooClose(path: Map<string, string>, cards: Record<string, { x: number; y: number }>, gap: number): string[] {
  const all = [...path].flatMap(([id, p]) => segs(p, id));
  const found: string[] = [];
  all.forEach((s, i) => {
    for (const t of all.slice(i + 1)) {
      if (s.id === t.id || s.h !== t.h || Math.abs(s.at - t.at) >= gap) continue;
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
    });
  }
});
