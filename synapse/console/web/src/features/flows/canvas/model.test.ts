import { describe, expect, it } from 'vitest';
import { fixtureCatalogue, fixtureFlowVersion } from '@/api/fixtures/data';
import type { FlowGraph } from '@/api';
import { lostCardV4, lostCardV5 } from '@/api/fixtures/lostCardLine';
import { attachmentsOf, autoLayout, bundlesOf, CARD_H, FOLD_WIDTH, kindOf, layoutFlow, neighbour, NODE_H, NODE_W, pathMarks, returnEdges, startWindow, summaryOf, toViewModel } from './model';

const version = (name: string, v: string) => {
  const found = fixtureFlowVersion(name, v);
  if (!found) throw new Error('no fixture');
  return found;
};
const n = (id: string, type = 'say') => ({ id, type });
const graph = (start: string, nodes: string[], edges: [string, string, string][]): FlowGraph => ({
  schema: 'synapse.flow/1', flow: 'x', description: '', start, nodes: nodes.map((id) => n(id)), edges: edges.map(([from, event, to]) => ({ from, event, to })),
});

describe('toViewModel', () => {
  it('converts card-lost with its saved layout and catalogue-derived labels', () => {
    const v = version('card-lost', 'v002');
    const model = toViewModel(v.graph, v.layout, fixtureCatalogue);
    expect(model.nodes).toHaveLength(8);
    expect(model.edges).toHaveLength(10);
    const greet = model.nodes.find((x) => x.id === 'greet');
    expect(greet).toMatchObject({ label: 'Hello, you have reached the…', subtitle: 'Say', x: 0, y: 0 });
    expect(model.nodes.find((x) => x.id === 'handoff')).toMatchObject({ x: 1600, y: 110 });
    expect(model.edges[2]).toEqual({ id: 'ask_card:failed:handoff', from: 'ask_card', to: 'handoff', event: 'failed', line: 'sorry-again' });
  });

  it('uses the id when there is no catalogue or the type has no text field', () => {
    const v = version('card-lost', 'v002');
    expect(toViewModel(v.graph, v.layout).nodes.every((x) => x.label === x.id)).toBe(true);
    expect(toViewModel(v.graph, v.layout, fixtureCatalogue).nodes.find((x) => x.id === 'finish')?.label).toBe('finish');
  });

  it('suffixes parallel edges so ids stay unique', () => {
    const model = toViewModel(graph('a', ['a', 'b'], [['a', 'go', 'b'], ['a', 'go', 'b'], ['a', 'go', 'b']]), null);
    expect(model.edges.map((e) => e.id)).toEqual(['a:go:b', 'a:go:b:1', 'a:go:b:2']);
  });

  it('drops edges whose ends are not steps', () => {
    expect(toViewModel(graph('a', ['a'], [['a', 'go', 'ghost']]), null).edges).toEqual([]);
  });

  it('keeps saved positions and lays out only the missing steps', () => {
    const g = graph('a', ['a', 'b'], [['a', 'go', 'b']]);
    const model = toViewModel(g, { a: { x: 999, y: 7 } });
    expect(model.nodes[0]).toMatchObject({ x: 999, y: 7 });
    expect(model.nodes[1]).toMatchObject({ x: 320, y: 0 });
  });
});

describe('autoLayout', () => {
  it('puts depth in columns by BFS from start, rows by first appearance', () => {
    const g = graph('a', ['a', 'b', 'c', 'd'], [['a', 'x', 'c'], ['a', 'y', 'b'], ['c', 'z', 'd'], ['b', 'z', 'd']]);
    expect(autoLayout(g)).toEqual({ a: { x: 0, y: 0 }, c: { x: 320, y: 0 }, b: { x: 320, y: 100 }, d: { x: 640, y: 0 } });
  });

  it('is deterministic', () => {
    const v = version('branch-hours', 'v001');
    expect(autoLayout(v.graph)).toEqual(autoLayout(v.graph));
  });

  it('puts steps start cannot reach in a final column, in node order', () => {
    const g = graph('a', ['a', 'b', 'u1', 'u2'], [['a', 'x', 'b']]);
    const at = autoLayout(g);
    expect(at['u1']).toEqual({ x: 640, y: 0 });
    expect(at['u2']).toEqual({ x: 640, y: 100 });
  });

  it('survives a cycle and a missing start', () => {
    expect(Object.keys(autoLayout(graph('a', ['a', 'b'], [['a', 'x', 'b'], ['b', 'x', 'a']])))).toHaveLength(2);
    expect(autoLayout(graph('nope', ['a'], []))['a']).toEqual({ x: 0, y: 0 });
  });

  it('wraps the 40-step chain into 5 bands of 8, with unique positions and no overlap', () => {
    const at = autoLayout(version('branch-hours', 'v001').graph);
    const spots = Object.values(at);
    expect(spots).toHaveLength(40);
    expect(new Set(spots.map((p) => `${String(p.x)},${String(p.y)}`)).size).toBe(40);
    // step_40 is also reached from step_02, so it takes a second row in band 0; the chain itself is 5 bands.
    const chain = Object.entries(at).filter(([id]) => id !== 'step_40').map(([, p]) => p.y);
    expect(new Set(chain).size).toBe(5);
    expect(at['step_01']).toEqual({ x: 0, y: 0 });
    expect(at['step_08']?.x).toBe(7 * 320);
    expect(at['step_09']?.x).toBe(0);
    expect(at['step_09']?.y).toBeGreaterThan(NODE_H);
  });

  it('pins NODE_H to the CSS height budget (title 2 x 18, subtitle 16, gap 2, padding 2 x 8, border 2 x 2)', () => {
    expect(NODE_H).toBe(2 * 8 + 2 * 18 + 2 + 16 + 2 * 2);
  });

  it('keeps the fixture layouts of card-lost left to right: x grows along every edge', () => {
    for (const v of ['v001', 'v002']) {
      const model = toViewModel(version('card-lost', v).graph, version('card-lost', v).layout);
      const x = (id: string) => model.nodes.find((node) => node.id === id)?.x ?? NaN;
      for (const edge of model.edges) expect(x(edge.to)).toBeGreaterThan(x(edge.from));
    }
  });
});

describe('kindOf and pathMarks', () => {
  it('maps known types to a group and falls back to neutral', () => {
    expect(kindOf('agent').group).toBe('agent');
    expect(kindOf('escalate').group).toBe('human');
    expect(kindOf('brand-new-type')).toEqual({ group: 'neutral', icon: 'flow' });
  });

  it('marks an edge taken only when the next entry is its target', () => {
    const model = toViewModel(version('card-lost', 'v002').graph, null);
    const marks = pathMarks(model.edges, [
      { step: 'greet', event: 'done', at: 't1' },
      { step: 'ask_card', event: 'failed', at: 't2' },
      { step: 'handoff', event: 'x', at: 't3' },
    ]);
    expect([...marks.edges]).toEqual(['greet:done:ask_card', 'ask_card:failed:handoff']);
    expect([...marks.nodes]).toEqual(['greet', 'ask_card', 'handoff']);
    expect(pathMarks(model.edges, [{ step: 'greet', event: 'done', at: 't' }]).edges.size).toBe(0);
  });
});

describe('neighbour', () => {
  const model = toViewModel(version('card-lost', 'v002').graph, version('card-lost', 'v002').layout);
  it('follows the first edge out to the right and the first edge in to the left', () => {
    expect(neighbour(model, 'greet', 'right')).toBe('ask_card');
    expect(neighbour(model, 'ask_card', 'left')).toBe('greet');
    expect(neighbour(model, 'greet', 'left')).toBeUndefined();
    expect(neighbour(model, 'finish', 'right')).toBeUndefined();
  });
  it('moves up and down inside a layer by y, and stops at the ends', () => {
    expect(neighbour(model, 'blocked', 'down')).toBe('handoff');
    expect(neighbour(model, 'handoff', 'up')).toBe('blocked');
    expect(neighbour(model, 'blocked', 'up')).toBeUndefined();
    expect(neighbour(model, 'handoff', 'down')).toBeUndefined();
    expect(neighbour(model, 'nope', 'up')).toBeUndefined();
  });
});

describe('startWindow', () => {
  const at = (id: string, x: number, y = 0) => ({ id, type: 'say', label: id, subtitle: 'Say', x, y });
  const row = [at('a', 0), at('b', 320), at('c', 640), at('d', 960), at('e', 1280), at('f', 1600)];
  it('is undefined when everything fits at the minimum zoom', () => {
    expect(startWindow(row, 'a', 2400, 600)).toBeUndefined();
  });
  it('keeps the start and the steps that fit after it when the graph is too wide', () => {
    // 800 px at zoom 0.6 with 10% padding each side shows about 1066 flow units.
    expect(startWindow(row, 'a', 800, 600)).toEqual(['a', 'b', 'c']);
    expect(startWindow(row, 'c', 800, 600)).toEqual(['c', 'd', 'e']);
    expect(startWindow(row, 'a', 800, 600)?.every((id) => id !== 'f')).toBe(true);
  });
  it('also limits the rows when the graph is too tall', () => {
    const tall = [at('a', 0), at('b', 0, 400), at('c', 0, 800), at('d', 0, 1200)];
    expect(startWindow(tall, 'a', 2400, 600)).toEqual(['a', 'b']);
  });
});

describe('lost_card_line v5', () => {
  const bundles = bundlesOf(lostCardV5);
  it('finds 13 return edges and 12 bundles: 8 lines and 4 stubs', () => {
    expect(returnEdges(lostCardV5).size).toBe(13);
    expect(bundles.filter((b) => !b.isReturn)).toHaveLength(8);
    expect(bundles.filter((b) => b.isReturn).map((b) => b.id)).toEqual(['lost_card>front', 'freeze_confirm>lost_card', 'order_confirm>lost_card', 'freeze>lost_card']);
  });
  it('marks front to bye as a fallback bundle', () => {
    expect(bundles.find((b) => b.id === 'front>bye')).toMatchObject({ events: ['timeout', 'max_turns'], fallback: true });
  });
  it('keeps the canvas edge ids, lines and events of each bundle in graph order', () => {
    expect(bundles.find((b) => b.id === 'freeze>lost_card')).toMatchObject({
      edgeIds: ['freeze:ok:lost_card', 'freeze:refused:lost_card', 'freeze:error:lost_card'],
      events: ['ok', 'refused', 'error'],
      lines: ['FROZEN_LINE', 'FREEZE_FAILED', 'FREEZE_UNKNOWN'],
      isReturn: true,
      fallback: false,
    });
  });
  it('gives 8 attachments: a prompt and each tool per AI step', () => {
    const a = attachmentsOf(lostCardV5, fixtureCatalogue);
    expect(a['front']).toHaveLength(3); expect(a['lost_card']).toHaveLength(5);
    expect(a['lost_card']?.filter((x) => x.stateChanging).map((x) => x.id)).toEqual(['lost_card:tool:request_freeze', 'lost_card:tool:order_replacement_card']);
    expect(a['lost_card']?.map((x) => x.label)).toEqual(['Prompt v5', 'List cards', 'Request freeze', 'Order replacement card', 'Recall memory']);
    expect(a['freeze']).toBeUndefined();
  });
  it('lays out in 3 columns by folding the tail, fitting 904 px at 95 percent or more', () => {
    const l = layoutFlow(lostCardV5, fixtureCatalogue);
    expect(l.columns).toBe(3);
    expect(l.positions['freeze']?.x).toBe(l.positions['freeze_confirm']?.x);
    expect(Math.min(1, FOLD_WIDTH / l.width)).toBeGreaterThanOrEqual(0.95);
    // The real fit: 904 by 628 canvas with 16 px padding per side.
    expect(Math.min(1, (904 - 32) / l.width, (628 - 32) / l.height)).toBeGreaterThanOrEqual(0.95);
  });
  it('sends every drawn bundle to a later column or, for a folded tail, the row below', () => {
    const at = layoutFlow(lostCardV5, fixtureCatalogue).positions;
    for (const b of bundles.filter((x) => !x.isReturn)) {
      const from = at[b.from]; const to = at[b.to];
      if (!from || !to) throw new Error(b.id);
      expect(to.x > from.x || (to.x === from.x && to.y > from.y), b.id).toBe(true);
    }
  });
});

describe('lost_card_line v4', () => {
  it('has 7 drawn bundles and 3 returns, and folds into 3 columns at 95 percent or more', () => {
    const bundles = bundlesOf(lostCardV4);
    expect(bundles.filter((b) => !b.isReturn)).toHaveLength(7);
    expect(bundles.filter((b) => b.isReturn).map((b) => b.id)).toEqual(['lost_card>front', 'freeze_confirm>lost_card', 'freeze>lost_card']);
    const l = layoutFlow(lostCardV4, fixtureCatalogue);
    expect(l.columns).toBe(3);
    expect(Math.min(1, (904 - 32) / l.width, (628 - 32) / l.height)).toBeGreaterThanOrEqual(0.95);
  });
});

describe('returnEdges and layoutFlow on bad input', () => {
  it('treats a self-loop as a return', () => {
    expect([...returnEdges(graph('a', ['a', 'b'], [['a', 'again', 'a'], ['a', 'go', 'b']]))]).toEqual([0]);
  });
  it('finds exactly one return in a two-step cycle', () => {
    expect([...returnEdges(graph('a', ['a', 'b'], [['a', 'x', 'b'], ['b', 'x', 'a']]))]).toEqual([1]);
  });
  it('puts an unreachable step in the last column', () => {
    const at = layoutFlow(graph('a', ['a', 'b', 'u'], [['a', 'x', 'b']])).positions;
    expect(at['u']?.x).toBeGreaterThan(at['b']?.x ?? Infinity);
  });
  it('does not throw on a missing start or an unreachable cycle, and places every step', () => {
    const g = graph('nope', ['a', 'b', 'c'], [['a', 'x', 'b'], ['b', 'x', 'c'], ['c', 'x', 'b']]);
    expect(Object.keys(layoutFlow(g).positions)).toHaveLength(3);
    expect(returnEdges(g).size).toBe(1);
    expect(Object.keys(layoutFlow(graph('a', ['a', 'u', 'v'], [['u', 'x', 'v'], ['v', 'x', 'u']])).positions)).toHaveLength(3);
  });
  it('folds a 6-step chain wider than FOLD_WIDTH once: 5 columns, not one vertical column', () => {
    const ids = ['s1', 's2', 's3', 's4', 's5', 's6'];
    const l = layoutFlow(graph('s1', ids, ids.slice(1).map((to, i) => [ids[i] ?? '', 'done', to])));
    expect(l.columns).toBe(5);
    expect(l.positions['s6']?.x).toBe(l.positions['s5']?.x);
  });
  it('keeps the 40-step chain in bands of 8 layers with no two cards overlapping', () => {
    const l = layoutFlow(version('branch-hours', 'v001').graph, fixtureCatalogue);
    const spots = Object.values(l.positions);
    expect(spots).toHaveLength(40);
    expect(l.columns).toBe(8);
    expect(new Set(spots.map((p) => p.x)).size).toBe(8);
    for (const [i, a] of spots.entries()) {
      for (const b of spots.slice(i + 1)) expect(Math.abs(a.x - b.x) < NODE_W && Math.abs(a.y - b.y) < CARD_H).toBe(false);
    }
  });
});

describe('summaryOf', () => {
  const step = (id: string) => lostCardV5.nodes.find((x) => x.id === id) ?? n(id);
  it('says what each kind of step does', () => {
    expect(summaryOf(step('lost_card'), fixtureCatalogue)).toBe('Lost card · 4 tools');
    expect(summaryOf(step('freeze_confirm'), fixtureCatalogue)).toBe('Before request_freeze');
    expect(summaryOf(step('freeze'), fixtureCatalogue)).toBe('Runs freeze_card');
    expect(summaryOf(step('human'), fixtureCatalogue)).toBe('Queue: general');
    expect(summaryOf(step('bye'), fixtureCatalogue)).toBe('Ends the call');
  });
  it('falls back to the agent id without a catalogue, and to the type name for a step with no fields', () => {
    expect(summaryOf(step('front'), undefined)).toBe('front_door · 2 tools');
    expect(summaryOf({ id: 'x', type: 'agent', tools: ['one'] }, undefined)).toBe('AI · 1 tool');
    expect(summaryOf({ id: 'x', type: 'brand_new' }, undefined)).toBe('Brand new');
  });
});
