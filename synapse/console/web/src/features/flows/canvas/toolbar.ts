/** Where the selected step's toolbar goes. Pure, so every real flow can be swept for it. */
import { NODE_W, NOTE_GAP, NOTE_H, STUB_SLOT } from './constants';
import type { Box, Scene } from './routes';

/** Toolbar box: about three icon buttons wide and 34 px tall. */
export const TOOLS = { w: 98, h: 34, gap: 6 } as const;

export interface ToolsAt {
  readonly place: 'above' | 'below';
  readonly lift: number;
  /** Left edge of the toolbar, from the card's left edge. */
  readonly dx: number;
  /** The toolbar's box in canvas coordinates. */
  readonly box: Box;
  /** How many cards, attachment rows, chips and stub labels of other steps it overlaps: 0 means a free spot. (Leaving the drawing is costed when choosing, but is not covering anything.) */
  readonly covers: number;
  /** What choosing it costs: overlap area weighted by what is covered, plus the part outside the drawing. */
  readonly cost: number;
}

interface Spot { readonly place: 'above' | 'below'; readonly dx: number; readonly lift: number; readonly box: Box }

const area = (a: Box, b: Box) => Math.max(0, Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x)) * Math.max(0, Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y));

/**
 * Above the card (past its own stubs) or below it (past its own stubs and attachment row), slid along the card's width in 16 px steps (the
 * centred spot first). The spot that covers least wins, a card counting most, then a chip or a stub label, and anything outside the drawing
 * counts like a card, but a spot that covers nothing always beats one that covers something. On a tie the earlier: above before below, the centre before the sides.
 */
export function toolsSpots(n: { readonly id: string; readonly x: number; readonly y: number }, scene: Scene, nodes: readonly { readonly id: string; readonly x: number; readonly y: number }[], hasAttachments: boolean): readonly ToolsAt[] {
  const own = scene.stubs.filter((s) => s.from === n.id);
  const up = TOOLS.gap + STUB_SLOT * own.filter((s) => s.above).length;
  const down = TOOLS.gap + STUB_SLOT * own.filter((s) => !s.above).length + (hasAttachments ? Math.max(0, ...scene.attachments.filter((a) => a.step === n.id).map((a) => a.below)) : 0) + (scene.notes.some((note) => note.step === n.id) ? NOTE_GAP + NOTE_H : 0);
  const others = [
    ...nodes.filter((o) => o.id !== n.id).map((o) => ({ box: { x: o.x, y: o.y, w: NODE_W, h: scene.cardH }, weight: 4 })),
    // An AI step's tool circles and their labels hang under its card: one column of the row per attachment, from the card bottom down.
    ...scene.attachments.filter((a) => a.step !== n.id).flatMap((a) => {
      const owner = nodes.find((o) => o.id === a.step);
      return owner ? [{ box: { x: a.cx - a.labelW / 2, y: owner.y + scene.cardH, w: a.labelW, h: a.below }, weight: 4 }] : [];
    }),
    ...scene.routes.map((r) => ({ box: r.chip, weight: 2 })),
    ...scene.stubs.filter((s) => s.from !== n.id).map((s) => ({ box: s.box, weight: 2 })),
    ...scene.notes.filter((note) => note.step !== n.id).map((note) => ({ box: note.box, weight: 2 })),
  ];
  const covers = (box: Box) => others.filter((o) => area(box, o.box) > 0).length;
  const cost = (box: Box) => others.reduce((sum, o) => sum + area(box, o.box) * o.weight, 0) + (TOOLS.w * TOOLS.h - area(box, scene.bounds)) * 4;
  const centre = (NODE_W - TOOLS.w) / 2;
  const slides = [centre, ...Array.from({ length: Math.floor((NODE_W - TOOLS.w) / 16) + 1 }, (_, i) => i * 16).filter((d) => d !== centre), NODE_W - TOOLS.w].sort((a, b) => Math.abs(a - centre) - Math.abs(b - centre));
  const spots: Spot[] = [
    ...slides.map((dx): Spot => ({ place: 'above', dx, lift: up, box: { x: n.x + dx, y: n.y - up - TOOLS.h, w: TOOLS.w, h: TOOLS.h } })),
    ...slides.map((dx): Spot => ({ place: 'below', dx, lift: down, box: { x: n.x + dx, y: n.y + scene.cardH + down, w: TOOLS.w, h: TOOLS.h } })),
  ];
  return spots.map((spot) => ({ ...spot, covers: covers(spot.box), cost: cost(spot.box) }));
}

/** The spot to use. */
export function toolsPlace(n: { readonly id: string; readonly x: number; readonly y: number }, scene: Scene, nodes: readonly { readonly id: string; readonly x: number; readonly y: number }[], hasAttachments: boolean): ToolsAt {
  const all = toolsSpots(n, scene, nodes, hasAttachments);
  // A spot that covers nothing beats any that covers something, however far outside the drawing it is; then the cheaper, the earlier on a tie.
  const free = all.filter((spot) => spot.covers === 0);
  const [first, ...rest] = free.length > 0 ? free : all;
  if (!first) throw new Error('no toolbar spots');
  return rest.reduce((a, b) => (b.cost < a.cost ? b : a), first);
}
