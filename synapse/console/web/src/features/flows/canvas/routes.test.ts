import { describe, expect, it } from 'vitest';
import type { FlowGraph } from '@/api';
import { fixtureCatalogue, fixtureFlowVersion } from '@/api/fixtures/data';
import { lostCardV4, lostCardV5 } from '@/api/fixtures/lostCardLine';
import { mainLineV5 } from '@/api/fixtures/realFlows';
import { allRealFlows } from '@/api/fixtures/allRealFlows';
import { bundlesOf, cardTextWidth, linesOf, textPx, NODE_H, layoutFlow, NODE_W, summaryOf, type Positions } from './model';
import { chipText, sceneOf, type Box, type Scene } from './routes';

const overlaps = (a: Box, b: Box) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

/** An attachment's column: from its step's card bottom (the band its dashed line crosses) through the circle and its label, as wide as the label. */
const rowBox = (a: Scene['attachments'][number], positions: Positions): Box => ({ x: a.cx - a.labelW / 2, y: (positions[a.step]?.y ?? 0) + NODE_H, w: a.labelW, h: a.below });
/** The label itself: under its circle (a level lower when dropped), as many lines as its text needs at its width. */
const labelBox = (a: Scene['attachments'][number]): Box => ({ x: a.cx - a.labelW / 2, y: a.cy + a.r + 4 + a.drop, w: a.labelW, h: 16 * linesOf(a.label, a.labelW) });

/** Every card, chip, stub and attachment (circle and label) as a named box. */
function boxesOf(scene: Scene, positions: Positions): [string, Box][] {
  return [
    ...Object.entries(positions).map(([id, p]): [string, Box] => [`card ${id}`, { x: p.x, y: p.y, w: NODE_W, h: scene.cardH }]),
    ...scene.routes.filter((r) => !r.bundle.isReturn).map((r): [string, Box] => [`chip ${r.bundle.id}`, r.chip]),
    ...scene.stubs.map((s): [string, Box] => [`stub ${s.from}>${s.bundles.map((b) => b.to).join(',')}`, s.box]),
    ...scene.notes.map((n): [string, Box] => [`note ${n.step}`, n.box]),
    ...scene.attachments.map((a): [string, Box] => [`attachment ${a.id}`, { x: a.cx - a.r, y: a.cy - a.r, w: 2 * a.r, h: 2 * a.r }]),
    ...scene.attachments.map((a): [string, Box] => [`label ${a.id}`, labelBox(a)]),
  ];
}

function collisions(scene: Scene, positions: Positions): string[] {
  const boxes = boxesOf(scene, positions);
  const found: string[] = [];
  boxes.forEach(([name, box], i) => {
    for (const [other, next] of boxes.slice(i + 1)) if (overlaps(box, next)) found.push(`${name} / ${other}`);
  });
  return found;
}

/** The straight H and V segments of a route path; the rounded corners (Q) only move the pen. */
function segments(path: string): Box[] {
  const out: Box[] = [];
  let x = 0; let y = 0;
  for (const [, cmd, args = ''] of path.matchAll(/([MLHVQC])([^MLHVQC]*)/g)) {
    const n = args.trim().split(/[\s,]+/).map(Number);
    const at = (i: number) => n[i] ?? NaN;
    if (cmd === 'H') { out.push({ x: Math.min(x, at(0)), y, w: Math.abs(at(0) - x), h: 0 }); x = at(0); }
    else if (cmd === 'V') { out.push({ x, y: Math.min(y, at(0)), w: 0, h: Math.abs(at(0) - y) }); y = at(0); }
    else { x = at(n.length - 2); y = at(n.length - 1); }
  }
  return out;
}

const RADIUS = 8;
/** The radius of each rounded corner (Q) of each drawn line: from the pen to the control point. */
function radii(scene: Scene): { id: string; radius: number }[] {
  const out: { id: string; radius: number }[] = [];
  for (const r of scene.routes) {
    let x = 0; let y = 0;
    for (const [, cmd, args = ''] of r.path.matchAll(/([MLHVQC])([^MLHVQC]*)/g)) {
      const n = args.trim().split(/[\s,]+/).map(Number);
      if (cmd === 'H') x = n[0] ?? NaN;
      else if (cmd === 'V') y = n[0] ?? NaN;
      else {
        if (cmd === 'Q') out.push({ id: r.bundle.id, radius: Math.round(Math.max(Math.abs((n[0] ?? NaN) - x), Math.abs((n[1] ?? NaN) - y)) * 10) / 10 });
        x = n[n.length - 2] ?? NaN; y = n[n.length - 1] ?? NaN;
      }
    }
  }
  return out;
}

const touches = (s: Box, b: Box) => s.x <= b.x + b.w && b.x <= s.x + s.w && s.y <= b.y + b.h && b.y <= s.y + s.h;

describe('sceneOf on lost_card_line', () => {
  const at = layoutFlow(lostCardV5, fixtureCatalogue).positions;
  const s = sceneOf(lostCardV5, at, fixtureCatalogue);

  it('v5: 4 routes, 4 stubs (one counted), 4 exit badges, 8 attachments, and no box overlaps another', () => {
    expect([s.routes.length, s.stubs.length, s.exits.length, s.attachments.length]).toEqual([4, 4, 4, 8]);
    expect(collisions(s, at)).toEqual([]);
  });

  it('draws no line through a card it does not start or end at, an attachment circle or a stub', () => {
    for (const r of s.routes) {
      expect(segments(r.path).length, r.bundle.id).toBeGreaterThan(0);
      for (const seg of segments(r.path)) {
        for (const [id, p] of Object.entries(at)) {
          if (id === r.bundle.from || id === r.bundle.to) continue;
          expect(touches(seg, { x: p.x, y: p.y, w: NODE_W, h: s.cardH }), `${r.bundle.id} through ${id}`).toBe(false);
        }
        for (const a of s.attachments) expect(touches(seg, { x: a.cx - a.r, y: a.cy - a.r, w: 2 * a.r, h: 2 * a.r }), `${r.bundle.id} under ${a.id}`).toBe(false);
        for (const stub of s.stubs) expect(touches(seg, stub.box), `${r.bundle.id} through stub ${stub.from}`).toBe(false);
      }
    }
  });

  it('ends each chip 12 px before its target when the place is free', () => {
    const chip = s.routes.find((r) => r.bundle.id === 'front>lost_card')?.chip;
    expect(chip && chip.x + chip.w).toBe(at['lost_card']?.x !== undefined ? at['lost_card'].x - 12 : NaN);
    // The event only names where the line goes, so the chip is an icon; the names stay in its tooltip.
    expect(s.routes.find((r) => r.bundle.id === 'front>lost_card')).toMatchObject({ chipText: '', says: true });
  });

  it('gives an AI step one counted chip above it and stacks stubs under the others, each whole', () => {
    const stub = (from: string) => s.stubs.find((x) => x.from === from);
    const top = (id: string) => at[id]?.y ?? NaN;
    expect(stub('lost_card')).toMatchObject({ above: true, text: '1' });
    expect((stub('lost_card')?.box.y ?? NaN) + (stub('lost_card')?.box.h ?? NaN)).toBeLessThanOrEqual(top('lost_card') - 8);
    for (const id of ['freeze', 'freeze_confirm', 'order_confirm']) {
      expect(stub(id)?.above, id).toBe(false);
      expect(stub(id)?.box.y, id).toBeGreaterThanOrEqual(top(id) + NODE_H);
    }
    expect(stub('order_confirm')?.text).toBe('lost_card yes +4');
    for (const x of s.stubs) expect(x.box.w, x.from).toBeGreaterThanOrEqual(7 * x.text.length + 16);
  });

  it('adds a return curve per way back when showReturns is set', () => {
    const shown = sceneOf(lostCardV5, at, fixtureCatalogue, { showReturns: true });
    expect(shown.routes.filter((r) => r.bundle.isReturn).map((r) => r.path)).toEqual(s.stubs.flatMap((x) => x.curves));
    expect(shown.routes.filter((r) => r.bundle.isReturn)).toHaveLength(4);
  });

  it('ends the 3 return curves into lost_card at 3 different heights on its right side', () => {
    const ends = s.stubs.flatMap((x) => x.bundles.flatMap((b, i) => (b.to === 'lost_card' ? [x.curves[i]?.split(' ').slice(-2).join(' ')] : [])));
    expect(ends).toHaveLength(3);
    expect(new Set(ends).size).toBe(3);
  });

  it('v4: no overlaps', () => {
    const at4 = layoutFlow(lostCardV4, fixtureCatalogue).positions;
    const s4 = sceneOf(lostCardV4, at4, fixtureCatalogue);
    expect(collisions(s4, at4)).toEqual([]);
  });
});

describe('chipText', () => {
  it('chipText: one name, two joined, then +N, each cut at 18 characters', () => {
    expect(chipText(['yes'])).toBe('yes');
    expect(chipText(['timeout', 'max_turns'])).toBe('timeout · max_turns');
    expect(chipText(['no', 'unclear', 'failed', 'timeout'])).toBe('no +3');
    expect(chipText(['confirm_order_replacement_card'])).toBe('confirm_order_repl…');
  });
});

describe('dense and large flows', () => {
  const tools = Array.from({ length: 12 }, (_, i) => `tool_${String(i + 1)}`);
  const targets = ['t1', 't2', 't3', 't4', 't5'];
  const dense: FlowGraph = {
    schema: 1, flow: 'dense', description: '', start: 'hub',
    nodes: [{ id: 'hub', type: 'agent', agent: 'lost_card', tools }, ...targets.map((id) => ({ id, type: 'say' }))],
    edges: Array.from({ length: 12 }, (_, i) => ({ from: 'hub', event: `outcome_number_${String(i + 1)}`, to: targets[i % 5] ?? 't1' })),
  };

  it('a step with 12 outcomes to 5 targets and 12 tools: chips collapse, the row is 5 tools and +7, no overlaps', () => {
    const at = layoutFlow(dense, fixtureCatalogue).positions;
    const s = sceneOf(dense, at, fixtureCatalogue);
    expect(s.routes).toHaveLength(5);
    expect(s.routes.find((r) => r.bundle.id === 'hub>t1')?.chipText).toBe('outcome_number_1 +2');
    expect(s.exits).toEqual([]);
    const row = s.attachments.filter((a) => a.step === 'hub');
    expect(row.map((a) => a.kind)).toEqual(['prompt', 'tool', 'tool', 'tool', 'tool', 'tool', 'more']);
    expect(row.at(-1)?.label).toBe('+7');
    expect(collisions(s, at)).toEqual([]);
  });

  it('the same 12 outcomes from a step that is not AI turn in lanes, with no overlaps and no line through a card', () => {
    const plain: FlowGraph = { ...dense, nodes: [{ id: 'hub', type: 'say' }, ...targets.map((id) => ({ id, type: 'say' }))] };
    const at = layoutFlow(plain, fixtureCatalogue).positions;
    const s = sceneOf(plain, at, fixtureCatalogue);
    expect(s.routes).toHaveLength(5);
    expect(collisions(s, at)).toEqual([]);
    // Four of the five lines turn: the two going up share one lane right of the hub, the two going down another.
    const lanes = new Set(s.routes.flatMap((r) => segments(r.path).filter((seg) => seg.w === 0 && seg.h > 0).map((seg) => seg.x)));
    expect(lanes.size).toBe(2);
    for (const r of s.routes) {
      for (const seg of segments(r.path)) {
        for (const [id, p] of Object.entries(at)) if (id !== r.bundle.from && id !== r.bundle.to) expect(touches(seg, { x: p.x, y: p.y, w: NODE_W, h: s.cardH }), `${r.bundle.id} through ${id}`).toBe(false);
      }
    }
  });

  const big: FlowGraph = (() => {
    const id = (k: number) => `step_${String(k).padStart(2, '0')}`;
    return {
      schema: 1, flow: 'big', description: '', start: id(1),
      nodes: Array.from({ length: 40 }, (_, k) => ({ id: id(k + 1), type: k % 5 === 0 ? 'agent' : 'say', tools: ['list_cards', 'request_freeze'] })),
      edges: Array.from({ length: 40 }, (_, k) => Array.from({ length: 12 }, (__, e) => ({ from: id(k + 1), event: `event_${String(e)}`, to: id(((k + 1 + (e % 4)) % 40) + 1) }))).flat(),
    };
  })();

  it('40 steps with 12 events each: layout and scene take under 12 ms', () => {
    sceneOf(big, layoutFlow(big, fixtureCatalogue).positions, fixtureCatalogue);
    // The fastest of 15 runs: a loaded machine slows runs, it does not make the fastest one slower than the code is; a real regression slows all of them.
    const times = Array.from({ length: 15 }, () => {
      const t0 = performance.now();
      sceneOf(big, layoutFlow(big, fixtureCatalogue).positions, fixtureCatalogue);
      return performance.now() - t0;
    }).sort((a, b) => a - b);
    expect(times[0]).toBeLessThan(12);
  });

  it('does not throw with positions for only half the steps', () => {
    const at = layoutFlow(big, fixtureCatalogue).positions;
    const half = Object.fromEntries(Object.entries(at).slice(0, 20));
    expect(() => sceneOf(big, half, fixtureCatalogue)).not.toThrow();
    expect(() => sceneOf(lostCardV5, {}, fixtureCatalogue)).not.toThrow();
  });

  it('routes a hand-dragged layout without throwing, chips included', () => {
    const v = fixtureFlowVersion('card-lost', 'v002');
    if (!v?.layout) throw new Error('no fixture');
    const s = sceneOf(v.graph, v.layout, fixtureCatalogue);
    expect(s.routes.every((r) => r.path.startsWith('M') && Number.isFinite(r.chip.x))).toBe(true);
  });
});

describe('real flows under layoutFlow', () => {
  for (const [name, graph] of Object.entries(allRealFlows)) {
    it(`${name}: no line through a card or an attachment row (band from the card bottom included), no box on another, every chip in a free spot, bounds hold everything`, () => {
      const layout = layoutFlow(graph, fixtureCatalogue);
      const at = layout.positions;
      const s = sceneOf(graph, at, fixtureCatalogue);
      expect(s.crowded).toEqual([]);
      expect(collisions(s, at)).toEqual([]);
      const crossings: string[] = [];
      for (const r of s.routes) {
        for (const seg of segments(r.path)) {
          for (const [id, p] of Object.entries(at)) if (id !== r.bundle.from && id !== r.bundle.to && touches(seg, { x: p.x, y: p.y, w: NODE_W, h: s.cardH })) crossings.push(`${r.bundle.id} through ${id}`);
          for (const a of s.attachments) if (touches(seg, rowBox(a, at))) crossings.push(`${r.bundle.id} under ${a.id}`);
          for (const st of s.stubs) if (touches(seg, st.box)) crossings.push(`${r.bundle.id} through stub ${st.from}`);
          for (const n of s.notes) if (touches(seg, n.box)) crossings.push(`${r.bundle.id} through note ${n.step}`);
          for (const e of s.exits) if (touches(seg, e.box)) crossings.push(`${r.bundle.id} under badge ${e.bundle.id}`);
        }
      }
      expect(crossings).toEqual([]);
      const b = s.bounds;
      const inside = (x: number, y: number) => x >= b.x - 0.01 && x <= b.x + b.w + 0.01 && y >= b.y - 0.01 && y <= b.y + b.h + 0.01;
      for (const [label, box] of boxesOf(s, at)) expect(inside(box.x, box.y) && inside(box.x + box.w, box.y + box.h), label).toBe(true);
      for (const r of s.routes) for (const seg of segments(r.path)) expect(inside(seg.x, seg.y) && inside(seg.x + seg.w, seg.y + seg.h), r.bundle.id).toBe(true);
      // Every corner is drawn at one radius: no run between two corners is too short for it.
      expect(radii(s).filter((r) => r.radius !== RADIUS)).toEqual([]);
      // Every chip holds its whole text (an icon chip its icon): nothing is cut.
      for (const r of s.routes) expect(r.chip.w, r.bundle.id).toBeGreaterThanOrEqual(r.chipText === '' ? 24 : 7 * r.chipText.length + 16);
      // No line goes into a shared exit; each of its sources has a badge inside its card instead.
      for (const e of s.exits) {
        expect(s.routes.some((r) => r.bundle.to === e.bundle.to), e.bundle.id).toBe(false);
        const p = at[e.bundle.from];
        expect(p && e.box.x >= p.x && e.box.y >= p.y + 10 && e.box.x + e.box.w <= p.x + NODE_W && e.box.y + e.box.h <= p.y + s.cardH, e.bundle.id).toBe(true);
      }
      // Aligned ports: a level source and target with no card between them are joined by one straight run.
      for (const r of s.routes) {
        const [a, b] = [at[r.bundle.from], at[r.bundle.to]];
        if (!a || b?.y !== a.y || b.x <= a.x) continue;
        const between = Object.entries(at).some(([id, p]) => id !== r.bundle.from && id !== r.bundle.to && p.x > a.x && p.x < b.x && Math.abs(p.y - a.y) < NODE_H);
        if (!between) expect(r.path, r.bundle.id).toMatch(/^M[\d.]+ [\d.]+ H[\d.]+$/);
      }
      // Every attachment label is whole: as wide as its longest word, its lines inside the row's depth.
      for (const a of s.attachments) {
        const words = a.label.split(/[\s_-]+/);
        expect(Math.max(...words.map((w) => textPx(w))), a.id).toBeLessThanOrEqual(a.labelW);
        const box = labelBox(a);
        expect(box.y + box.h, a.id).toBeLessThanOrEqual((at[a.step]?.y ?? 0) + NODE_H + a.below);
      }
      // Every card summary is whole in its two lines, beside the card's exit badges.
      // ...and the title fits the card height the flow gets.
      for (const node of graph.nodes) {
        const width = cardTextWidth(new Set(bundlesOf(graph).filter((b) => b.isExit && b.from === node.id).map((b) => b.to)).size);
        expect(linesOf(summaryOf(node, fixtureCatalogue), width), `${node.id}: ${summaryOf(node, fixtureCatalogue)}`).toBeLessThanOrEqual(2);
        expect(16 * linesOf(node.id, width, 13) + 2 * 16, node.id).toBeLessThanOrEqual(s.cardH - 16);
      }
      // The layout's size is the scene's: a fit to either shows everything.
      expect([b.x, b.y, b.w, b.h]).toEqual([0, 0, layout.width, layout.height]);
    });
  }
});

describe('long step ids', () => {
  it('makes every card of the flow tall enough for the longest id, whole, and keeps lines and boxes apart', () => {
    const id = 'collect_the_callers_full_card_number_and_the_expiry_date_now';
    const graph: FlowGraph = { schema: 1, flow: 'long', description: '', start: id, nodes: [{ id, type: 'agent', agent: 'lost_card', tools: ['list_cards'] }, { id: 'finish', type: 'end' }], edges: [{ from: id, event: 'done', to: 'finish' }] };
    const l = layoutFlow(graph, fixtureCatalogue);
    const s = sceneOf(graph, l.positions, fixtureCatalogue);
    expect(s.cardH).toBe(NODE_H + 16 * (linesOf(id, cardTextWidth(0), 13) - 1));
    expect(s.cardH).toBeGreaterThan(NODE_H);
    expect(collisions(s, l.positions)).toEqual([]);
    expect([s.bounds.w, s.bounds.h]).toEqual([l.width, l.height]);
  });
});

describe('main_line v5: shared exits', () => {
  const l = layoutFlow(mainLineV5, fixtureCatalogue);
  const s = sceneOf(mainLineV5, l.positions, fixtureCatalogue);
  it('draws human and bye as shared exits: badges on the 4 agents, a note each, no line into them', () => {
    expect(new Set(s.exits.map((e) => e.bundle.to))).toEqual(new Set(['human', 'bye']));
    expect(s.exits).toHaveLength(8);
    expect(s.notes.map((n) => [n.step, n.sources]).sort()).toEqual([['bye', 4], ['human', 4]]);
    expect(s.routes.filter((r) => r.bundle.to === 'human' || r.bundle.to === 'bye')).toEqual([]);
    // the exit column is right of every other card
    const others = Object.entries(l.positions).filter(([id]) => id !== 'human' && id !== 'bye').map(([, p]) => p.x + NODE_W);
    expect(l.positions['human']?.x).toBeGreaterThan(Math.max(...others));
  });
  it('keeps the edge ids on each badge, so diff and path marks find it', () => {
    expect(s.exits.find((e) => e.bundle.id === 'front>bye')?.bundle.edgeIds).toEqual(['front:timeout:bye', 'front:max_turns:bye']);
  });
});
