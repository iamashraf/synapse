/** Positions for a whole flow: layers by longest path, folded tails, gaps sized from the routing plan. Pure. */
import type { Catalogue, FlowGraph } from '@/api';
import { attachmentsOf, canonical, bundlesFrom, chipText, groupBy, stubText, textWidth, walk, type Attachment, type Bundle, type FlowLayoutResult, type Walk } from './bundles';
import { ATTACH_BELOW, FOLD_WIDTH, ATTACH_R, ATTACH_STEP, BAND_GAP, CHIP_H, LABEL_W, LANE, LAYERS_PER_BAND, MIN_GAP, NODE_H, NODE_W, PROVISIONAL, ROW_SPACE, STUB_SLOT, TOOLBAR_ROOM } from './constants';
import { planOf, rowReach } from './plan';

/** Layers by longest path (returns dropped), unreachable steps last, each layer ordered by its neighbours' mean row. */
function rank(graph: FlowGraph, walked: Walk, bundles: readonly Bundle[]): string[][] {
  const drawn = bundles.filter((b) => !b.isReturn && walked.reached.has(b.from) && walked.reached.has(b.to));
  const preds = groupBy(drawn, (b) => b.to);
  const succs = groupBy(drawn, (b) => b.from);
  const waiting = new Map<string, number>([...preds].map(([id, list]) => [id, list.length]));
  const layer = new Map<string, number>();
  const queue = graph.nodes.map((node) => node.id).filter((id) => walked.reached.has(id) && !waiting.has(id));
  for (const id of queue) {
    const here = layer.get(id) ?? 0;
    layer.set(id, here);
    for (const b of succs.get(id) ?? []) {
      layer.set(b.to, Math.max(layer.get(b.to) ?? 0, here + 1));
      const left = (waiting.get(b.to) ?? 1) - 1;
      waiting.set(b.to, left);
      if (left === 0) queue.push(b.to);
    }
  }
  const last = Math.max(-1, ...layer.values()) + 1;
  const layers: string[][] = [];
  for (const id of walked.order) {
    const l = walked.reached.has(id) ? (layer.get(id) ?? 0) : last;
    layer.set(id, l);
    (layers[l] ??= []).push(id);
  }
  const row = new Map<string, number>();
  const reindex = (list: readonly string[]) => { list.forEach((id, i) => row.set(id, i)); };
  layers.forEach(reindex);
  const sortBy = (l: number, near: Map<string, Bundle[]>, other: (b: Bundle) => string) => {
    const list = layers[l] ?? [];
    const key = new Map(list.map((id) => {
      const rows = (near.get(id) ?? []).map(other).filter((n) => layer.get(n) !== l).map((n) => row.get(n) ?? 0);
      return [id, rows.length > 0 ? rows.reduce((a, b) => a + b, 0) / rows.length : (row.get(id) ?? 0)];
    }));
    list.sort((a, b) => (key.get(a) ?? 0) - (key.get(b) ?? 0));
    reindex(list);
  };
  for (let l = 1; l < layers.length; l += 1) sortBy(l, preds, (b) => b.from);
  for (let l = layers.length - 2; l >= 0; l -= 1) sortBy(l, succs, (b) => b.to);
  return layers.filter((list) => list.length > 0);
}

/** Last-column steps with one incoming line and none out move under their source, one per source. */
function tailFolds(layers: readonly (readonly string[])[], bundles: readonly Bundle[]): Map<string, string> {
  const drawn = bundles.filter((b) => !b.isReturn);
  const lastLayer = layers.at(-1) ?? [];
  const folds = new Map<string, string>();
  const used = new Set<string>();
  for (const id of lastLayer) {
    const into = drawn.filter((b) => b.to === id);
    const source = into[0]?.from;
    if (into.length !== 1 || source === undefined || used.has(source) || lastLayer.includes(source) || drawn.some((b) => b.from === id)) continue;
    folds.set(id, source);
    used.add(source);
  }
  return folds;
}

function place(graph: FlowGraph, layers: readonly (readonly string[])[], folds: ReadonlyMap<string, string>, bundles: readonly Bundle[], attachments: Readonly<Record<string, readonly Attachment[]>>): FlowLayoutResult {
  const child = new Map([...folds].map(([c, parent]) => [parent, c]));
  const cols = layers
    .map((list) => list.filter((id) => !folds.has(id)).flatMap((id) => { const c = child.get(id); return c === undefined ? [id] : [id, c]; }))
    .filter((list) => list.length > 0);
  const stubs = new Map<string, number>();
  for (const b of bundles) if (b.isReturn) stubs.set(b.from, (stubs.get(b.from) ?? 0) + 1);
  const hasRow = (id: string) => (attachments[id]?.length ?? 0) > 0;
  const above = (id: string) => (hasRow(id) ? (stubs.get(id) ?? 0) * STUB_SLOT : 0);
  const below = (id: string) => (hasRow(id) ? ATTACH_BELOW : (stubs.get(id) ?? 0) * STUB_SLOT);

  // Stack each column; a step with a step folded under it leaves room for that line's chip.
  const y = new Map<string, number>();
  const colOf = new Map<string, number>();
  cols.forEach((list, c) => {
    let cursor = 0;
    for (const id of list) {
      colOf.set(id, c);
      cursor += above(id);
      y.set(id, cursor);
      // The next step's toolbar needs a free band of its own height under this one, past any stubs or attachment row.
      cursor += NODE_H + below(id) + ROW_SPACE + TOOLBAR_ROOM + (child.has(id) ? CHIP_H + 6 : 0);
    }
  });
  const yOf = (id: string) => y.get(id) ?? 0;

  // Line each column up with the column before: the middle target (in row order) sits level with its source.
  const drawn = bundles.filter((b) => !b.isReturn && colOf.has(b.from) && colOf.has(b.to));
  for (let c = 1; c < cols.length; c += 1) {
    const first = c - (c % LAYERS_PER_BAND);
    if (c === first) continue;
    const into = drawn.filter((b) => colOf.get(b.to) === c && (colOf.get(b.from) ?? c) < c && (colOf.get(b.from) ?? -1) >= first);
    const near = into.filter((b) => colOf.get(b.from) === c - 1);
    const pick = (near.length > 0 ? near : into).sort((a, b) => yOf(a.to) - yOf(b.to));
    const anchor = pick[Math.floor((pick.length - 1) / 2)];
    if (!anchor) continue;
    const shift = yOf(anchor.from) - yOf(anchor.to);
    for (const id of cols[c] ?? []) y.set(id, yOf(id) + shift);
  }

  // Bands of 8 layers, each under the one before.
  let bandTop = 0;
  for (let first = 0; first < cols.length; first += LAYERS_PER_BAND) {
    const ids = cols.slice(first, first + LAYERS_PER_BAND).flat();
    const top = Math.min(...ids.map((id) => yOf(id) - above(id)));
    const bottom = Math.max(...ids.map((id) => yOf(id) + NODE_H + below(id)));
    for (const id of ids) y.set(id, yOf(id) - top + bandTop);
    bandTop += bottom - top + BAND_GAP;
  }

  // Route once with columns far apart to learn the lanes, chips and attachment overhang of each gap, then set the gaps.
  const xAt = (xs: readonly number[]) => Object.fromEntries([...colOf].map(([id, c]) => [id, { x: xs[c % LAYERS_PER_BAND] ?? 0, y: yOf(id) }]));
  const count = Math.min(cols.length, LAYERS_PER_BAND);
  const trial = planOf(graph, xAt(Array.from({ length: count }, (_, k) => k * PROVISIONAL)), bundles, attachments);
  const column = (x: number) => Math.round(x / PROVISIONAL);
  const chips = new Array<number>(count).fill(0);
  // Past 3 lines into one step the entries are under 20 px apart, so their chips stagger back along the run: leave room for that.
  const fanIn = new Map<string, number>();
  for (const leg of trial.legs) if (leg.kind !== 'fold') fanIn.set(leg.bundle.to, (fanIn.get(leg.bundle.to) ?? 0) + 1);
  for (const leg of trial.legs) {
    const target = column(leg.points.at(-1)?.[0] ?? 0);
    const n = fanIn.get(leg.bundle.to) ?? 1;
    const staggers = n > 3 ? Math.ceil((CHIP_H + 2) * (n - 1) / (NODE_H - 12)) : 1;
    const w = textWidth(chipText(leg.bundle.events));
    if (leg.kind !== 'fold') chips[target] = Math.max(chips[target] ?? 0, staggers * (w + 14) - 14);
  }
  const overhang = new Array<number>(count).fill(0);
  // The furthest a row may reach, as the routing assumes it does, so the gaps keep it clear of the column before.
  for (const [step, list] of Object.entries(attachments)) {
    const k = colOf.get(step) ?? 0;
    if (list.length > 0) overhang[k % LAYERS_PER_BAND] = Math.max(overhang[k % LAYERS_PER_BAND] ?? 0, -rowReach(0, list.length));
  }
  const colX = [overhang[0] ?? 0];
  for (let k = 0; k + 1 < count; k += 1) {
    const turns = LANE * (trial.lanes.get(k * PROVISIONAL + NODE_W) ?? 0);
    const gap = Math.max(MIN_GAP + turns + (chips[k + 1] ?? 0), turns + 24 + (overhang[k + 1] ?? 0));
    colX.push((colX[k] ?? 0) + NODE_W + gap);
  }
  const positions = xAt(colX);

  // Bounds: cards, stubs, attachment rows with their labels, and line paths (the same as sceneOf's bounds, chips aside: they sit on the lines).
  const final = planOf(graph, positions, bundles, attachments);
  const boxes: [number, number, number, number][] = [];
  for (const [id, p] of Object.entries(positions)) {
    const rowLeft = final.rows[id];
    const count = attachments[id]?.length ?? 0;
    const pad = LABEL_W / 2 - ATTACH_R;
    const left = rowLeft === undefined ? p.x : Math.min(p.x, rowLeft - pad);
    const right = rowLeft === undefined ? p.x + NODE_W : Math.max(p.x + NODE_W, rowLeft + (count - 1) * ATTACH_STEP + 2 * ATTACH_R + pad);
    boxes.push([left, p.y - above(id), right, p.y + NODE_H + below(id)]);
  }
  for (const b of bundles) {
    const p = positions[b.from];
    if (b.isReturn && p) boxes.push([p.x, p.y, p.x + textWidth(stubText(b)), p.y]);
  }
  for (const leg of final.legs) for (const [x, py] of leg.points) boxes.push([x, py, x, py]);
  const minX = Math.min(...boxes.map((b) => b[0]));
  const minY = Math.min(...boxes.map((b) => b[1]));
  const shifted: Record<string, { x: number; y: number }> = {};
  for (const [id, p] of Object.entries(positions)) shifted[id] = { x: p.x - minX, y: p.y - minY };
  return {
    positions: shifted,
    columns: count,
    width: boxes.length > 0 ? Math.max(...boxes.map((b) => b[2])) - minX : 0,
    height: boxes.length > 0 ? Math.max(...boxes.map((b) => b[3])) - minY : 0,
  };
}

/** Three-ish columns for the redesigned canvas: bundles, returns dropped, tail folded when wider than FOLD_WIDTH, wrapped in bands of 8 layers. */
export function layoutFlow(input: FlowGraph, catalogue?: Catalogue): FlowLayoutResult {
  const graph = canonical(input);
  const walked = walk(graph);
  const bundles = bundlesFrom(graph, walked.returns);
  const attachments = attachmentsOf(graph, catalogue);
  const layers = rank(graph, walked, bundles);
  const once = place(graph, layers, new Map(), bundles, attachments);
  if (layers.length > LAYERS_PER_BAND || once.width <= FOLD_WIDTH) return once;
  const folds = tailFolds(layers, bundles);
  return folds.size === 0 ? once : place(graph, layers, folds, bundles, attachments);
}

