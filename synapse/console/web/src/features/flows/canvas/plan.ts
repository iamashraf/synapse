/** Where each bundle leaves and enters, and the corners of its path, from positions alone. Pure. */
import type { FlowGraph } from '@/api';
import { cardHeight, chipLabel, chipWidth, groupBy, rowOf, stubText, textWidth, type Attachment, type Bundle } from './bundles';
import { ATTACH_R, COUNT_GAP, MIN_GAP, LANE, NODE_H, NODE_W, RADIUS, STUB_H, STUB_SLOT, type Positions } from './constants';

export type LegKind = 'right' | 'top' | 'bottom' | 'fold' | 'back';
export type Point = readonly [number, number];

export interface Leg {
  readonly bundle: Bundle;
  readonly kind: LegKind;
  /** Corners of the orthogonal path, first at the source, last on the target. */
  readonly points: readonly Point[];
}

export interface Plan {
  readonly legs: readonly Leg[];
  /** Left edge of each AI step's attachment row (circle boxes). */
  readonly rows: Readonly<Record<string, number>>;
  /** x of each vertical line leaving a card's top or bottom, by step. */
  readonly verticals: Readonly<Record<string, { readonly top: readonly number[]; readonly bottom: readonly number[] }>>;
  /** Vertical lanes used right of each column, keyed by the column's right edge. */
  readonly lanes: ReadonlyMap<number, number>;
}

export interface StubSpot {
  readonly from: string;
  /** One for a stub under a card; every way back for a counted chip above an AI step's card. */
  readonly bundles: readonly Bundle[];
  readonly above: boolean;
  /** Full width: the text never gets cut. */
  readonly box: { readonly x: number; readonly y: number; readonly w: number; readonly h: number };
  /** The stub's text, or the count for a counted chip. */
  readonly text: string;
}

/** Width of the counted chip: the return icon (12), a gap (4), the count and the padding, rounded up (measured in the browser). */
export const countWidth = (count: number): number => textWidth(String(count)) + 24;

/**
 * Where the ways back sit. An AI step's attachments fill the space under it, so above it all its ways back share one counted
 * chip at the card's left (the names are its tooltip); any other step stacks one stub per way back under its card.
 * Shared by layoutFlow, planOf and sceneOf, so all three reserve and draw the same boxes.
 */
export function stubsOf(bundles: readonly Bundle[], positions: Positions, attachments: Readonly<Record<string, readonly Attachment[]>>, h: number = NODE_H): StubSpot[] {
  const out: StubSpot[] = [];
  for (const [from, list] of groupBy(bundles.filter((b) => b.isReturn && positions[b.from]), (b) => b.from)) {
    const p = positions[from];
    if (!p) continue;
    if ((attachments[from]?.length ?? 0) > 0) {
      out.push({ from, bundles: list, above: true, box: { x: p.x, y: p.y - COUNT_GAP - STUB_H, w: countWidth(list.length), h: STUB_H }, text: String(list.length) });
    } else {
      list.forEach((b, k) => { out.push({ from, bundles: [b], above: false, box: { x: p.x, y: p.y + h + 6 + STUB_SLOT * k, w: textWidth(stubText(b)), h: STUB_H }, text: stubText(b) }); });
    }
  }
  return out;
}
/** Offsets for n ports spread around 0, at most `step` apart and inside the card's height less 6 px each end. */
function spread(n: number, step: number, h: number): number[] {
  const gap = n > 1 ? Math.min(step, (h - 12) / (n - 1)) : 0;
  return Array.from({ length: n }, (_, i) => (i - (n - 1) / 2) * gap);
}

interface Rect { readonly x: number; readonly y: number; readonly w: number; readonly h: number }
interface Choice { readonly kind: LegKind; readonly y?: number }

/** A segment (zero width or height) or box comes within `pad` of another box. */
const near = (a: Rect, b: Rect, pad: number) => a.x < b.x + b.w + pad && b.x - pad < a.x + a.w && a.y < b.y + b.h + pad && b.y - pad < a.y + a.h;
const hSeg = (x1: number, x2: number, y: number): Rect => ({ x: Math.min(x1, x2), y, w: Math.abs(x2 - x1), h: 0 });
const vSeg = (x: number, y1: number, y2: number): Rect => ({ x, y: Math.min(y1, y2), w: 0, h: Math.abs(y2 - y1) });
/** Width of an attachment row's labels, which are wider than its circles. */
export const rowWidth = (list: readonly Attachment[]): number => { const row = rowOf(list); return (list.length - 1) * row.step + row.labelW; };
/** The leftmost an attachment row (labels included) can reach under a card at x, whichever lines leave the card's bottom. */
export const rowReach = (x: number, list: readonly Attachment[]) => Math.min(x + NODE_W / 2 - rowWidth(list) / 2, x + NODE_W - 64 - rowWidth(list));

/**
 * Where each drawn bundle leaves and enters, and the corners of its path, from the positions alone.
 * Shared by layoutFlow (to size the gaps) and sceneOf (to draw), so both agree.
 * A line that passes other columns (or leaves an AI step's corner) runs in its target's row when that row is clear
 * of cards, stubs and attachment rows; else in the nearest clear row, turning in a lane of the gap before its target.
 */
export function planOf(graph: FlowGraph, positions: Positions, bundles: readonly Bundle[], attachments: Readonly<Record<string, readonly Attachment[]>>): Plan {
  const H = cardHeight(graph);
  const ai = new Set(graph.nodes.filter((node) => node.type === 'agent').map((node) => node.id));
  const at = (id: string) => positions[id] ?? { x: 0, y: 0 };
  const drawn = bundles.filter((b) => !b.isReturn && !b.isExit && positions[b.from] && positions[b.to]);
  const xs = [...new Set(Object.values(positions).map((p) => p.x))];
  const skips = (from: number, to: number) => xs.some((x) => x >= from + NODE_W && x + NODE_W <= to);
  // A fold runs straight down a column to the step below; when another card overlaps the column between them (even a few px off it) the line goes round like any backward line.
  const isFold = (b: Bundle) =>
    at(b.to).x === at(b.from).x && at(b.to).y > at(b.from).y && !Object.entries(positions).some(([id, p]) => id !== b.from && id !== b.to && p.x < at(b.from).x + NODE_W && at(b.from).x < p.x + NODE_W && p.y > at(b.from).y && p.y < at(b.to).y);
  /** Left edge of the gap before x: the right edge of the nearest column left of it. */
  const gapLeft = (x: number) => {
    const lefts = xs.map((v) => v + NODE_W).filter((r) => r <= x);
    return lefts.length > 0 ? Math.max(...lefts) : x - MIN_GAP;
  };

  // What a line must keep clear of: cards, stubs (full text width) and attachment rows with their labels (wherever the row may slide).
  const obstacles: { readonly owner: string; readonly card: boolean; readonly box: Rect; readonly line?: boolean }[] = [];
  for (const [id, p] of Object.entries(positions)) obstacles.push({ owner: id, card: true, box: { x: p.x, y: p.y, w: NODE_W, h: H } });
  for (const stub of stubsOf(bundles, positions, attachments, H)) obstacles.push({ owner: stub.from, card: false, box: stub.box });
  for (const [step, list] of Object.entries(attachments)) {
    const p = positions[step];
    if (!p || list.length === 0) continue;
    const left = rowReach(p.x, list);
    // From the card bottom: the band down to the circles carries the dashed attachment lines.
    obstacles.push({ owner: step, card: false, box: { x: left, y: p.y + H, w: p.x + NODE_W - left, h: rowOf(list).below } });
  }
  const outer = Math.min(0, ...obstacles.map((o) => o.box.y)) - 12;
  /** Clear of everything but the source's own boxes and the target's card. Crossing another line is fine; running along it is not. */
  const clear = (segs: readonly Rect[], from: string, to: string) =>
    segs.every((seg) => obstacles.every((o) => o.owner === from || (o.owner === to && o.card) || (o.line === true && seg.h > 0) || !near(seg, o.box, 10)));
  /** Candidate rows for a run from x1 to x2: the target's entry first, then just above or below each box in the way, nearest first. */
  const rowsNear = (x1: number, x2: number, e: number) => {
    const ys = [e];
    for (const o of obstacles) if (o.box.x < x2 && x1 < o.box.x + o.box.w) ys.push(o.box.y - 12, o.box.y + o.box.h + 12);
    return [...new Set(ys)].sort((a, b) => Math.abs(a - e) - Math.abs(b - e) || a - b);
  };

  // Entry heights on each target's left side. Lines from above enter higher the closer their source, lines from below lower, so none cross.
  const entry = new Map<string, number>();
  for (const [to, list] of groupBy(drawn.filter((b) => !isFold(b)), (b) => b.to)) {
    const centre = at(to).y + H / 2;
    const side = (b: Bundle) => Math.sign(at(b.from).y + H / 2 - centre);
    const sorted = [...list].sort((a, b) => side(a) - side(b) || (side(a) < 0 ? at(b.from).x - at(a.from).x : at(a.from).x - at(b.from).x) || at(a.from).y - at(b.from).y);
    const offsets = spread(sorted.length, 20, H);
    // Sources in the target's own row: the nearest enters straight (the middle offset), the next above it, the next below, so its run does not lie on another line's final run.
    const level = sorted.filter((b) => side(b) === 0).sort((a, b) => at(b.from).x - at(a.from).x);
    if (level.length > 2) {
      const from = sorted.findIndex((b) => side(b) === 0);
      // All sources level with the target: slots centre-out (0, above, below, ...), so the nearest line runs straight in.
      const step = Math.min(20, 24 / Math.ceil((level.length - 1) / 2));
      const slots = level.length === sorted.length ? level.map((_, i) => (i === 0 ? 0 : (i % 2 === 1 ? -1 : 1) * step * Math.ceil(i / 2))) : offsets.slice(from, from + level.length);
      const order = [...slots].sort((a, b) => Math.abs(a) - Math.abs(b) || a - b);
      level.forEach((b, i) => { entry.set(b.id, centre + (order[i] ?? 0)); });
      sorted.forEach((b, i) => { if (side(b) !== 0) entry.set(b.id, centre + (offsets[i] ?? 0)); });
    } else {
      offsets.forEach((offset, i) => { const b = sorted[i]; if (b) entry.set(b.id, centre + offset); });
    }
  }

  const legs = new Map<string, Leg>();
  const verticals: Record<string, { top: number[]; bottom: number[] }> = {};
  const lanes = new Map<number, number>();
  /** The next free lane of the gap whose left edge is `key`. */
  const take = (key: number) => {
    const k = lanes.get(key) ?? 0;
    lanes.set(key, k + 1);
    return key + 16 + LANE * k;
  };
  const bySource = groupBy(drawn, (b) => b.from);
  for (const from of [...bySource.keys()].sort((a, b) => at(a).y - at(b).y || at(a).x - at(b).x)) {
    const list = bySource.get(from) ?? [];
    const s = at(from);
    const right = s.x + NODE_W;
    const bottom = s.y + H;
    const mid = s.y + H / 2;
    const into = (b: Bundle) => entry.get(b.id) ?? at(b.to).y;
    // The right side faces a target that is level with the card and not past another column.
    const faces = list.some((b) => !isFold(b) && at(b.to).x >= right && !skips(s.x, at(b.to).x) && Math.abs(at(b.to).y - s.y) < H);
    const sideOf = (y: number) => (y < s.y - 6 ? 'top' : y > bottom + 6 ? 'bottom' : undefined);
    const edge = (side: 'top' | 'bottom') => (side === 'top' ? s.y : bottom);
    const choose = (b: Bundle): Choice => {
      const t = at(b.to);
      if (isFold(b)) return { kind: 'fold' };
      if (t.x < right) return { kind: 'back' };
      const skip = skips(s.x, t.x);
      if (!skip && !(ai.has(from) && faces && Math.abs(t.y - s.y) >= H)) return { kind: 'right' };
      const e = into(b);
      const cx = right - 12;
      const direct = sideOf(e);
      // A row taken by one line is kept clear for the next, so two lines never run on top of each other.
      const keep = (choice: Choice, x1: number, x2: number, y: number): Choice => { obstacles.push({ owner: '', card: false, box: hSeg(x1, x2, y), line: true }); return choice; };
      if (direct && clear([vSeg(cx, edge(direct), e), hSeg(cx, t.x, e)], from, b.to)) return keep({ kind: direct }, cx, t.x, e);
      if (!skip) return { kind: 'right' };
      // The lane `tail` will take next in that gap.
      const gx = gapLeft(t.x) + 16 + LANE * (lanes.get(gapLeft(t.x)) ?? 0);
      for (const y of rowsNear(s.x, t.x, e)) {
        const side = sideOf(y);
        if (side && clear([vSeg(cx, edge(side), y), hSeg(cx, gx, y), vSeg(gx, y, e)], from, b.to)) return keep({ kind: side, y }, cx, gx, y);
      }
      const lx = right + 16;
      const y = rowsNear(right, t.x, e).find((v) => clear([vSeg(lx, mid, v), hSeg(lx, gx, v), vSeg(gx, v, e)], from, b.to)) ?? outer;
      return keep({ kind: 'right', y }, lx, gx, y);
    };
    const choices = new Map(list.map((b) => [b.id, choose(b)]));
    const of = (kind: LegKind) => list.filter((b) => choices.get(b.id)?.kind === kind);
    const run = (b: Bundle) => (isFold(b) ? at(b.to).y : (choices.get(b.id)?.y ?? into(b)));
    /** Into the target: from a lane in the gap before it when the line ran in another row. */
    const tail = (b: Bundle, y: number): Point[] => {
      const t = at(b.to);
      if (y === into(b)) return [[t.x, into(b)]];
      const gx = take(gapLeft(t.x));
      return [[gx, y], [gx, into(b)], [t.x, into(b)]];
    };

    // Top and bottom exits: the nearest row leaves closest to the corner, so a farther line never crosses a nearer one.
    const top = of('top').sort((a, b) => run(b) - run(a));
    const below = [...of('bottom'), ...of('fold')].sort((a, b) => run(a) - run(b));
    // A folded step's line keeps its chip inside the card's width when it can.
    const cornerX = (i: number) => right - 12 - 12 * i;
    const belowX = below.map((b, i) => (isFold(b) ? Math.min(cornerX(i), right - chipWidth(b, chipLabel(b, graph)) / 2 - 2) : cornerX(i)));
    verticals[from] = { top: top.map((_, i) => cornerX(i)), bottom: belowX };
    top.forEach((b, i) => legs.set(b.id, { bundle: b, kind: 'top', points: [[cornerX(i), s.y], [cornerX(i), run(b)], ...tail(b, run(b))] }));
    below.forEach((b, i) => {
      const x = belowX[i] ?? cornerX(i);
      legs.set(b.id, isFold(b)
        ? { bundle: b, kind: 'fold', points: [[x, bottom], [x, at(b.to).y]] }
        : { bundle: b, kind: 'bottom', points: [[x, bottom], [x, run(b)], ...tail(b, run(b))] });
    });

    // Right-side exits, 12 px apart in row order. A line that turns takes a lane: the innermost goes to the farthest row.
    const side = [...of('right'), ...of('back')].sort((a, b) => run(a) - run(b));
    const exits = new Map(spread(side.length, 12, H).map((offset, i) => [side[i]?.id ?? '', mid + offset]));
    // Aligned ports: a line into the next column leaves at its entry height when the card side reaches it, so it runs straight with no jog.
    // The other exits keep their order and move at least 12 px clear of it.
    const straight = (b: Bundle) => choices.get(b.id)?.kind === 'right' && choices.get(b.id)?.y === undefined;
    const jogs = (b: Bundle) => { const d = Math.abs((exits.get(b.id) ?? mid) - into(b)); return d > 0 && d < 2 * RADIUS; };
    // First choice: the line enters the target at its exit height, when that keeps it 12 px from, and in order with, the target's other entries.
    for (const b of side) {
      if (!straight(b) || !jogs(b)) continue;
      const y = exits.get(b.id) ?? mid;
      const t = at(b.to);
      const others = drawn.filter((o) => o.to === b.to && o.id !== b.id && !isFold(o)).map((o) => entry.get(o.id) ?? t.y);
      if (y >= t.y + 6 && y <= t.y + H - 6 && others.every((v) => Math.abs(v - y) >= 12 && Math.sign(v - y) === Math.sign(v - into(b)))) entry.set(b.id, y);
    }
    if (side.length <= 5 && side.some((b) => straight(b) && jogs(b))) {
      const pins = new Map<number, number>();
      side.forEach((b, i) => {
        const e = into(b);
        if (!straight(b)) return;
        if (e - 12 * i < s.y + 6 || e + 12 * (side.length - 1 - i) > bottom - 6) return;
        if ([...pins].every(([j, v]) => (j < i ? e - v >= 12 * (i - j) : v - e >= 12 * (j - i)))) pins.set(i, e);
      });
      let last = -Infinity;
      side.forEach((b, i) => {
        const pin = pins.get(i);
        if (pin !== undefined) { exits.set(b.id, pin); last = pin; return; }
        const next = [...pins].filter(([j]) => j > i).sort((a, c) => a[0] - c[0])[0];
        const high = next ? next[1] - 12 * (next[0] - i) : bottom - 6 - 12 * (side.length - 1 - i);
        const y = Math.min(Math.max(exits.get(b.id) ?? mid, last + 12), high);
        exits.set(b.id, y);
        last = y;
      });
    }
    const turning = side.filter((b) => choices.get(b.id)?.kind === 'back' || exits.get(b.id) !== run(b));
    const up = turning.filter((b) => run(b) < (exits.get(b.id) ?? mid));
    const down = turning.filter((b) => !up.includes(b)).reverse();
    // Shared channels: the lines that turn the same way leave from one port and run down one lane, each turning off at its own row.
    // A line going back round its target keeps a lane of its own.
    const laneX = new Map<string, number>();
    for (const group of [up, down]) {
      let trunk: { x: number; y: number } | undefined;
      for (const b of group) {
        if (choices.get(b.id)?.kind === 'back') { laneX.set(b.id, take(right)); continue; }
        const ys = group.filter((o) => choices.get(o.id)?.kind !== 'back').map((o) => exits.get(o.id) ?? mid);
        trunk ??= { x: take(right), y: group === up ? Math.min(...ys) : Math.max(...ys) };
        laneX.set(b.id, trunk.x);
        exits.set(b.id, trunk.y);
      }
    }
    for (const b of side) {
      const y = exits.get(b.id) ?? mid;
      const t = at(b.to);
      const x = laneX.get(b.id);
      if (x === undefined) legs.set(b.id, { bundle: b, kind: 'right', points: [[right, y], [t.x, y]] });
      else if (choices.get(b.id)?.kind === 'back') legs.set(b.id, { bundle: b, kind: 'back', points: [[right, y], [x, y], [x, t.y - 16], [t.x - 16, t.y - 16], [t.x - 16, into(b)], [t.x, into(b)]] });
      else legs.set(b.id, { bundle: b, kind: 'right', points: [[right, y], [x, y], [x, run(b)], ...tail(b, run(b))] });
    }
  }

  // Attachment rows sit under the card, never past its right edge and left of every line that leaves its bottom.
  const rows: Record<string, number> = {};
  for (const [step, list] of Object.entries(attachments)) {
    const s = positions[step];
    if (!s || list.length === 0) continue;
    const row = rowOf(list);
    const width = (list.length - 1) * row.step + 2 * ATTACH_R;
    // The last label (wider than its circle) stays 6 px clear of the line.
    const limit = Math.min(s.x + NODE_W, ...(verticals[step]?.bottom ?? []).map((x) => x - (row.labelW / 2 - ATTACH_R) - 6));
    rows[step] = Math.min(s.x + NODE_W / 2 - width / 2, limit - width);
  }
  return { legs: drawn.flatMap((b) => legs.get(b.id) ?? []), rows, verticals, lanes };
}

