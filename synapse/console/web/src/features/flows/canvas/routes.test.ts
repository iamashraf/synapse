import { describe, expect, it } from 'vitest';
import type { FlowGraph } from '@/api';
import { fixtureCatalogue, fixtureFlowVersion } from '@/api/fixtures/data';
import { lostCardV4, lostCardV5 } from '@/api/fixtures/lostCardLine';
import { accountLineV1, generalLineV2, mainLineV5 } from '@/api/fixtures/realFlows';
import { NODE_H, layoutFlow, NODE_W, type Positions } from './model';
import { chipText, sceneOf, type Box, type Scene } from './routes';

const overlaps = (a: Box, b: Box) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

/** An attachment's column: from its step's card bottom (the band its dashed line crosses) through the circle and the 44 px label, to 157 px. */
const rowBox = (a: Scene['attachments'][number], positions: Positions): Box => ({ x: a.cx - 22, y: (positions[a.step]?.y ?? 0) + NODE_H, w: 44, h: 157 - NODE_H });

/** Every card, chip, stub and attachment (circle and label) as a named box. */
function boxesOf(scene: Scene, positions: Positions): [string, Box][] {
  return [
    ...Object.entries(positions).map(([id, p]): [string, Box] => [`card ${id}`, { x: p.x, y: p.y, w: NODE_W, h: NODE_H }]),
    ...scene.routes.filter((r) => !r.bundle.isReturn).map((r): [string, Box] => [`chip ${r.bundle.id}`, r.chip]),
    ...scene.stubs.map((s): [string, Box] => [`stub ${s.bundle.id}`, s.box]),
    ...scene.attachments.map((a): [string, Box] => [`attachment ${a.id}`, rowBox(a, positions)]),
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

const touches = (s: Box, b: Box) => s.x <= b.x + b.w && b.x <= s.x + s.w && s.y <= b.y + b.h && b.y <= s.y + s.h;

describe('sceneOf on lost_card_line', () => {
  const at = layoutFlow(lostCardV5, fixtureCatalogue).positions;
  const s = sceneOf(lostCardV5, at, fixtureCatalogue);

  it('v5: 8 routes, 8 chips, 4 stubs, 8 attachments, and no box overlaps another', () => {
    expect([s.routes.length, s.stubs.length, s.attachments.length]).toEqual([8, 4, 8]);
    expect(collisions(s, at)).toEqual([]);
  });

  it('draws no line through a card it does not start or end at, an attachment circle or a stub', () => {
    for (const r of s.routes) {
      expect(segments(r.path).length, r.bundle.id).toBeGreaterThan(0);
      for (const seg of segments(r.path)) {
        for (const [id, p] of Object.entries(at)) {
          if (id === r.bundle.from || id === r.bundle.to) continue;
          expect(touches(seg, { x: p.x, y: p.y, w: NODE_W, h: NODE_H }), `${r.bundle.id} through ${id}`).toBe(false);
        }
        for (const a of s.attachments) expect(touches(seg, { x: a.cx - a.r, y: a.cy - a.r, w: 2 * a.r, h: 2 * a.r }), `${r.bundle.id} under ${a.id}`).toBe(false);
        for (const stub of s.stubs) expect(touches(seg, stub.box), `${r.bundle.id} through stub ${stub.bundle.id}`).toBe(false);
      }
    }
  });

  it('ends each chip 12 px before its target when the place is free', () => {
    const chip = s.routes.find((r) => r.bundle.id === 'front>lost_card')?.chip;
    expect(chip && chip.x + chip.w).toBe(at['lost_card']?.x !== undefined ? at['lost_card'].x - 12 : NaN);
    expect(s.routes.find((r) => r.bundle.id === 'front>lost_card')).toMatchObject({ chipText: 'handoff_lost_card', says: true });
  });

  it('puts the stub above a step that has attachments and below the others', () => {
    const stub = (from: string) => s.stubs.find((x) => x.bundle.from === from);
    const top = (id: string) => at[id]?.y ?? NaN;
    // The line up to human leaves the top corner, so the stub box stops short of it; the text stays whole.
    expect(stub('lost_card')).toMatchObject({ above: true, text: 'front handoff_front_door' });
    expect(stub('lost_card')?.box.w).toBeLessThan(7 * 'front handoff_front_door'.length + 16);
    expect((stub('lost_card')?.box.y ?? NaN) + (stub('lost_card')?.box.h ?? NaN)).toBeLessThanOrEqual(top('lost_card'));
    for (const id of ['freeze', 'freeze_confirm', 'order_confirm']) {
      expect(stub(id)?.above, id).toBe(false);
      expect(stub(id)?.box.y, id).toBeGreaterThanOrEqual(top(id) + NODE_H);
    }
    expect(stub('order_confirm')?.text).toBe('lost_card yes +4');
  });

  it('adds the 4 return curves when showReturns is set', () => {
    const shown = sceneOf(lostCardV5, at, fixtureCatalogue, { showReturns: true });
    expect(shown.routes).toHaveLength(12);
    expect(shown.routes.filter((r) => r.bundle.isReturn).map((r) => r.path)).toEqual(s.stubs.map((x) => x.curve));
  });

  it('ends the 3 return curves into lost_card at 3 different heights on its right side', () => {
    const ends = s.stubs.filter((x) => x.bundle.to === 'lost_card').map((x) => x.curve.split(' ').slice(-2).join(' '));
    expect(ends).toHaveLength(3);
    expect(new Set(ends).size).toBe(3);
  });

  it('v4: 7 routes, 3 stubs, 8 attachments, no overlaps', () => {
    const at4 = layoutFlow(lostCardV4, fixtureCatalogue).positions;
    const s4 = sceneOf(lostCardV4, at4, fixtureCatalogue);
    expect([s4.routes.length, s4.stubs.length, s4.attachments.length]).toEqual([7, 3, 7]);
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
    // Four of the five lines turn, each in its own lane right of the hub.
    const lanes = new Set(s.routes.flatMap((r) => segments(r.path).filter((seg) => seg.w === 0 && seg.h > 0).map((seg) => seg.x)));
    expect(lanes.size).toBe(4);
    for (const r of s.routes) {
      for (const seg of segments(r.path)) {
        for (const [id, p] of Object.entries(at)) if (id !== r.bundle.from && id !== r.bundle.to) expect(touches(seg, { x: p.x, y: p.y, w: NODE_W, h: NODE_H }), `${r.bundle.id} through ${id}`).toBe(false);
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

  it('40 steps with 12 events each: layout and scene take under 20 ms', () => {
    sceneOf(big, layoutFlow(big, fixtureCatalogue).positions, fixtureCatalogue);
    // The fastest of 15 runs: a loaded machine slows runs, it does not make the fastest one slower than the code is; a real regression slows all of them.
    const times = Array.from({ length: 15 }, () => {
      const t0 = performance.now();
      sceneOf(big, layoutFlow(big, fixtureCatalogue).positions, fixtureCatalogue);
      return performance.now() - t0;
    }).sort((a, b) => a - b);
    expect(times[0]).toBeLessThan(20);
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
  const flows: [string, FlowGraph][] = [['lost_card_line v4', lostCardV4], ['lost_card_line v5', lostCardV5], ['account_line v1', accountLineV1], ['general_line v2', generalLineV2], ['main_line v5', mainLineV5]];
  for (const [name, graph] of flows) {
    it(`${name}: no line through a card or an attachment row (band from the card bottom included), no box on another, every chip in a free spot, bounds hold everything`, () => {
      const layout = layoutFlow(graph, fixtureCatalogue);
      const at = layout.positions;
      const s = sceneOf(graph, at, fixtureCatalogue);
      expect(s.crowded).toEqual([]);
      expect(collisions(s, at)).toEqual([]);
      const crossings: string[] = [];
      for (const r of s.routes) {
        for (const seg of segments(r.path)) {
          for (const [id, p] of Object.entries(at)) if (id !== r.bundle.from && id !== r.bundle.to && touches(seg, { x: p.x, y: p.y, w: NODE_W, h: NODE_H })) crossings.push(`${r.bundle.id} through ${id}`);
          for (const a of s.attachments) if (touches(seg, rowBox(a, at))) crossings.push(`${r.bundle.id} under ${a.id}`);
        }
      }
      expect(crossings).toEqual([]);
      const b = s.bounds;
      const inside = (x: number, y: number) => x >= b.x - 0.01 && x <= b.x + b.w + 0.01 && y >= b.y - 0.01 && y <= b.y + b.h + 0.01;
      for (const [label, box] of boxesOf(s, at)) expect(inside(box.x, box.y) && inside(box.x + box.w, box.y + box.h), label).toBe(true);
      for (const r of s.routes) for (const seg of segments(r.path)) expect(inside(seg.x, seg.y) && inside(seg.x + seg.w, seg.y + seg.h), r.bundle.id).toBe(true);
      // The layout's size is the scene's: a fit to either shows everything.
      expect([b.x, b.y, b.w, b.h]).toEqual([0, 0, layout.width, layout.height]);
    });
  }
});
