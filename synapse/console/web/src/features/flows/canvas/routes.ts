/** Lines, chips, return stubs and attachment circles of the redesigned canvas, drawn from step positions. Pure. */
import type { Catalogue, FlowGraph } from '@/api';
import {
  canonical, cardHeight,
  ATTACH_GAP, ATTACH_R, attachmentsOf, bundlesOf, rowOf, CHIP_H, chipLabel, chipWidth, EXIT_D, EXIT_GAP, EXIT_INSET, groupBy, RADIUS, NODE_W, NOTE_GAP, NOTE_H, planOf, stubsOf,
  type Attachment, type Bundle, type Point, type Positions,
} from './model';

export { chipText } from './model';

export interface Box { readonly x: number; readonly y: number; readonly w: number; readonly h: number }
/** A drawn bundle. For a return (only with showReturns) the path is the dashed curve and the chip is its stub's box: draw the stub, not a chip. chipText '' is an icon chip. */
export interface Route { readonly bundle: Bundle; readonly path: string; readonly chip: Box; readonly chipText: string; readonly says: boolean }
/** A stub under a card (one way back, with its text) or a counted chip above an AI step's card (all its ways back; text is the count). */
export interface Stub { readonly from: string; readonly bundles: readonly Bundle[]; readonly box: Box; readonly above: boolean; readonly text: string; readonly curves: readonly string[] }
/** A badge inside the source card for a connection into a shared exit. */
export interface ExitBadge { readonly bundle: Bundle; readonly box: Box }
/** The note under a shared exit card: how many steps leave through it. */
export interface ExitNote { readonly step: string; readonly sources: number; readonly box: Box }
/** labelW and below come from its row (rowOf): the label is drawn that wide and ends `below` px under the card. */
export interface PlacedAttachment extends Attachment { readonly cx: number; readonly cy: number; readonly r: number; readonly labelW: number; readonly below: number; readonly drop: number }
export interface Scene {
  readonly routes: readonly Route[];
  readonly stubs: readonly Stub[];
  readonly attachments: readonly PlacedAttachment[];
  readonly exits: readonly ExitBadge[];
  readonly notes: readonly ExitNote[];
  /** Every card's height (cardHeight). */
  readonly cardH: number;
  /** Cards, chips, stubs, attachment circles with their labels, and every line and drawn return curve. */
  readonly bounds: Box;
  /** Bundles whose chip found no free spot and sits where it overlaps least. Empty for layoutFlow positions of real flows. */
  readonly crowded: readonly string[];
}

/** A chip ends this far before its target, and slides back in steps of this size. */
const CLEAR = 12;

const num = (n: number) => String(Math.round(n * 10) / 10);

/** An orthogonal path through the points, corners rounded. */
function pathOf(points: readonly Point[]): string {
  const pts = points.filter((p, i) => {
    const prev = points[i - 1];
    const next = points[i + 1];
    if (p[0] === prev?.[0] && p[1] === prev[1]) return false;
    // A middle point on a straight run is not a corner.
    return !(prev && next && ((prev[0] === p[0] && p[0] === next[0]) || (prev[1] === p[1] && p[1] === next[1])));
  });
  const [first, ...rest] = pts;
  if (!first) return '';
  let d = `M${num(first[0])} ${num(first[1])}`;
  let prev = first;
  rest.forEach((p, i) => {
    const next = rest[i + 1];
    const vertical = p[0] === prev[0];
    if (!next) {
      d += vertical ? ` V${num(p[1])}` : ` H${num(p[0])}`;
      return;
    }
    const r = Math.min(RADIUS, Math.abs(p[0] - prev[0] + p[1] - prev[1]) / 2, Math.abs(next[0] - p[0] + next[1] - p[1]) / 2);
    d += vertical ? ` V${num(p[1] - Math.sign(p[1] - prev[1]) * r)}` : ` H${num(p[0] - Math.sign(p[0] - prev[0]) * r)}`;
    d += ` Q${num(p[0])} ${num(p[1])} ${num(p[0] + Math.sign(next[0] - p[0]) * r)} ${num(p[1] + Math.sign(next[1] - p[1]) * r)}`;
    prev = p;
  });
  return d;
}

/** Chip places along a path, from 12 px before the target back towards the source: each run from its end. */
function chipSpots(points: readonly Point[], w: number): Box[] {
  const spots: Box[] = [];
  for (let i = points.length - 1; i > 0; i -= 1) {
    const [bx, by] = points[i] ?? [0, 0];
    const [ax, ay] = points[i - 1] ?? [0, 0];
    if (ax === bx && ay === by) continue;
    if (ay === by) {
      const dir = Math.sign(bx - ax);
      for (let edge = bx - dir * CLEAR; dir * (edge - dir * w - ax) >= 0; edge -= dir * CLEAR) {
        spots.push({ x: dir > 0 ? edge - w : edge, y: by - CHIP_H / 2, w, h: CHIP_H });
      }
    } else {
      const dir = Math.sign(by - ay);
      for (let mid = by - dir * (CLEAR + CHIP_H / 2); dir * (mid - dir * (CHIP_H / 2) - ay) >= 0; mid -= dir * CLEAR) {
        spots.push({ x: bx - w / 2, y: mid - CHIP_H / 2, w, h: CHIP_H });
      }
    }
  }
  return spots;
}

const hits = (a: Box, b: Box) => a.x < b.x + b.w + 2 && b.x < a.x + a.w + 2 && a.y < b.y + b.h + 2 && b.y < a.y + a.h + 2;

/**
 * Everything the canvas draws besides the cards. Routes and chip spots follow the layout rules from the real positions,
 * so a hand-dragged layout gets the same rules; no overlap is promised for it, only for layoutFlow positions.
 * Bundles whose ends have no position are left out.
 */
export function sceneOf(input: FlowGraph, positions: Positions, catalogue?: Catalogue, options?: { readonly showReturns?: boolean }): Scene {
  const graph = canonical(input);
  const H = cardHeight(graph);
  const bundles = bundlesOf(graph);
  const attached = attachmentsOf(graph, catalogue);
  const plan = planOf(graph, positions, bundles, attached);
  const taken: Box[] = graph.nodes.flatMap((node) => {
    const p = positions[node.id];
    return p ? [{ x: p.x, y: p.y, w: NODE_W, h: H }] : [];
  });

  const attachments: PlacedAttachment[] = [];
  for (const [step, list] of Object.entries(attached)) {
    const p = positions[step];
    const left = plan.rows[step];
    if (!p || left === undefined) continue;
    const row = rowOf(list);
    list.forEach((a, i) => {
      const placed = { ...a, cx: left + ATTACH_R + i * row.step, cy: p.y + H + ATTACH_GAP + ATTACH_R, r: ATTACH_R, labelW: row.labelW, below: row.below, drop: i % 2 === 1 ? row.drop : 0 };
      attachments.push(placed);
      // The circle, its label below it, and the band above it that its dashed line crosses.
      taken.push({ x: placed.cx - row.labelW / 2, y: p.y + H, w: row.labelW, h: row.below });
    });
  }

  // Ways back: stubsOf places them; each curve runs from its stub's left side round to the target's right side.
  const stubs: Stub[] = [];
  const curves: Point[] = [];
  const spots = stubsOf(bundles, positions, attached, H).map((st) => ({ ...st, sy: st.box.y + st.box.h / 2 }));
  // Curves into one step end at their own heights on its right side, top to bottom in the order their stubs sit.
  const ends = new Map<Bundle, number>();
  const into = spots.flatMap((st) => st.bundles.map((b) => ({ b, sy: st.sy })));
  for (const list of groupBy(into, (p) => p.b.to).values()) {
    const t = positions[list[0]?.b.to ?? ''];
    if (!t) continue;
    const sorted = [...list].sort((a, b) => a.sy - b.sy);
    sorted.forEach((p, i) => { ends.set(p.b, sorted.length > 1 ? t.y + 10 + ((H - 20) * i) / (sorted.length - 1) : Math.min(Math.max(p.sy, t.y + 10), t.y + H - 10)); });
  }
  for (const { from, bundles: list, box, above, text, sy } of spots) {
    const sx = box.x;
    const paths = list.map((b) => {
      const t = positions[b.to];
      const ex = (t?.x ?? 0) + NODE_W + 4;
      const ey = ends.get(b) ?? sy;
      if (t && options?.showReturns) curves.push([sx, sy], [sx - 56, sy], [ex + 64, ey], [ex, ey]);
      return t ? `M${num(sx)} ${num(sy)} C ${num(sx - 56)} ${num(sy)}, ${num(ex + 64)} ${num(ey)}, ${num(ex)} ${num(ey)}` : `M${num(sx)} ${num(sy)}`;
    });
    stubs.push({ from, bundles: list, box, above, text, curves: paths });
    taken.push(box);
  }

  // Exit badges inside each source card's right side, from the bottom up, 2 to a column; a note under each shared exit card.
  const exits: ExitBadge[] = [];
  for (const [from, list] of groupBy(bundles.filter((b) => b.isExit && positions[b.to]), (b) => b.from)) {
    const p = positions[from];
    if (!p) continue;
    list.forEach((b, k) => {
      const col = Math.floor(k / 2);
      const inCol = Math.min(2, list.length - 2 * col);
      const row = k % 2;
      exits.push({ bundle: b, box: { x: p.x + NODE_W - EXIT_INSET - EXIT_D - col * (EXIT_D + 2 * EXIT_GAP), y: p.y + H - 4 - (inCol - row) * (EXIT_D + EXIT_GAP) + EXIT_GAP, w: EXIT_D, h: EXIT_D } });
    });
  }
  const notes: ExitNote[] = [];
  for (const [step, list] of groupBy(bundles.filter((b) => b.isExit), (b) => b.to)) {
    const p = positions[step];
    if (!p) continue;
    const box = { x: p.x, y: p.y + H + NOTE_GAP, w: NODE_W, h: NOTE_H };
    notes.push({ step, sources: new Set(list.map((b) => b.from)).size, box });
    taken.push(box);
  }

  const crowded: string[] = [];
  const overlap = (a: Box) => taken.reduce((sum, b) => sum + (hits(a, b) ? (Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x) + 2) * (Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y) + 2) : 0), 0);
  const routes: Route[] = plan.legs.map((leg) => {
    const text = chipLabel(leg.bundle, graph);
    const width = chipWidth(leg.bundle, text);
    const last = leg.points.at(-1) ?? [0, 0];
    const spots = chipSpots(leg.points, width);
    let chip = spots.find((spot) => !taken.some((box) => hits(spot, box)));
    if (!chip) {
      // No free spot: take the one that overlaps least (the first on a tie) and say so.
      crowded.push(leg.bundle.id);
      chip = spots.reduce<Box | undefined>((best, spot) => (best && overlap(best) <= overlap(spot) ? best : spot), undefined) ?? { x: last[0], y: last[1] - CHIP_H / 2, w: width, h: CHIP_H };
    }
    taken.push(chip);
    return { bundle: leg.bundle, path: pathOf(leg.points), chip, chipText: text, says: leg.bundle.lines.some((line) => line !== undefined) };
  });
  if (options?.showReturns) {
    for (const stub of stubs) stub.bundles.forEach((b, i) => { routes.push({ bundle: b, path: stub.curves[i] ?? '', chip: stub.box, chipText: stub.text, says: b.lines.some((line) => line !== undefined) }); });
  }

  // A curve stays inside its control points, so they bound it.
  const all = [...taken, ...[...plan.legs.flatMap((leg) => leg.points), ...curves].map(([x, y]) => ({ x, y, w: 0, h: 0 }))];
  const left = Math.min(...all.map((b) => b.x));
  const top = Math.min(...all.map((b) => b.y));
  const bounds = all.length > 0
    ? { x: left, y: top, w: Math.max(...all.map((b) => b.x + b.w)) - left, h: Math.max(...all.map((b) => b.y + b.h)) - top }
    : { x: 0, y: 0, w: 0, h: 0 };
  return { routes, stubs, attachments, exits, notes, cardH: H, bounds, crowded };
}
