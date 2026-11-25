/** Sizes and spacings shared by the layout, the routing plan and the canvas. No logic. */
export const NODE_W = 176;
/** The card height; FlowCanvas.css sets the same. An AI step's attachments hang below it. */
export const NODE_H = 60;
/** One layer step where a new step is placed by hand (nextSlot). */
export const COLUMN_GAP = 320;
/** A long chain wraps after this many layers, so it never becomes one unreadable row. */
export const LAYERS_PER_BAND = 8;
export const BAND_GAP = 80;
export const ATTACH_GAP = 36;
/** 904 px canvas minus 16 px fit padding per side: fold the tail when the layout is wider. */
export const FOLD_WIDTH = 872;
export const FALLBACK_EVENTS = ['timeout', 'max_turns', 'error', 'failed'] as const;
export const ATTACH_R = 14;
export const ATTACH_STEP = 48;
export const CHIP_H = 18;
export const STUB_H = 18;
/** One stub plus the 6 px between it and the card or the stub before it. */
export const STUB_SLOT = 24;
/** Card bottom to the bottom of the attachment labels: an AI step is 157 px tall in all (spike). */
export const ATTACH_BELOW = 97;
/** An attachment label is this wide, centred under its circle. */
export const LABEL_W = 48;
/** Past this many tools the row shows 5 and a "+N" attachment. */
export const MAX_TOOLS = 6;
export const ROW_SPACE = 24;
/** Rows are ROW_SPACE apart (24); the selected step's toolbar and its 6 px gap are 40: this much more keeps a free band for it above every step below another. */
export const TOOLBAR_ROOM = 16;
export const MIN_GAP = 48;
export const LANE = 24;
/** Column spacing for the first routing pass, before the real gaps are known. */
export const PROVISIONAL = 100_000;

export type Positions = Readonly<Record<string, { readonly x: number; readonly y: number }>>;
