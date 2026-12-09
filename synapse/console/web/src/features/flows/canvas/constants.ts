/** Sizes and spacings shared by the layout, the routing plan and the canvas. No logic. */
export const NODE_W = 176;
/** The card height (cardHeight adds lines for a long step id); FlowCanvas sets it inline. An AI step's attachments hang below it. 64: two 24 px exit badges stack under the top tags. */
export const NODE_H = 64;
/** One layer step where a new step is placed by hand (nextSlot). */
export const COLUMN_GAP = 320;
/** A long chain wraps after this many layers, so it never becomes one unreadable row. */
export const LAYERS_PER_BAND = 8;
export const BAND_GAP = 80;
export const ATTACH_GAP = 36;
/** 904 px canvas minus 16 px fit padding per side: fold the tail when the layout is wider. */
export const FOLD_WIDTH = 872;
/** 628 px canvas minus the same padding: with FOLD_WIDTH, the canvas the layout aims to fit. */
export const FIT_HEIGHT = 596;
/** The lowest zoom a fit picks before it crops (FIT.minZoom in model.ts). */
export const FIT_MIN = 0.75;
export const FALLBACK_EVENTS = ['timeout', 'max_turns', 'error', 'failed'] as const;
export const ATTACH_R = 14;
export const ATTACH_STEP = 48;
/** Chips and stubs are 24 px tall: a pointer target of at least WCAG 2.5.8's 24 px at 100 percent. */
export const CHIP_H = 24;
export const STUB_H = 24;
/** One stub plus the 6 px between it and the card or the stub before it. */
export const STUB_SLOT = 30;
/** The counted return chip sits this far above its card, clear of the Start tag (which pokes 8 px above the card). */
export const COUNT_GAP = 8;
/** Exit badges: 24 px circles (a WCAG 2.5.8 target at 100 percent) inside the card's right side, 2 per column, 2 px apart, 6 px in from the right edge and 4 from the bottom. */
export const EXIT_D = 24;
export const EXIT_GAP = 2;
export const EXIT_INSET = 6;
/** The note under a shared exit card: its top gap and height. */
export const NOTE_GAP = 6;
export const NOTE_H = 18;
/** Card bottom to the bottom of the attachment labels: an AI step is 157 px tall in all (spike). */
export const ATTACH_BELOW = 97;
/** An attachment label is at least this wide, centred under its circle; a row with longer words gets wider labels (rowOf). */
export const LABEL_W = 48;
/** Past this width a label's longest word breaks inside: the text stays whole, on more lines. */
export const LABEL_MAX = 120;
export const LINE_H = 16;
/** Past this many tools the row shows 5 and a "+N" attachment. */
export const MAX_TOOLS = 6;
export const ROW_SPACE = 24;
/** Rows are ROW_SPACE apart (24); the selected step's toolbar and its 6 px gap are 40: this much more keeps a free band for it above every step below another. */
export const TOOLBAR_ROOM = 16;
export const MIN_GAP = 48;
export const LANE = 24;
/** Every line corner has this radius, so no run between two corners may be shorter than twice it. */
export const RADIUS = 8;
/** Column spacing for the first routing pass, before the real gaps are known. */
export const PROVISIONAL = 100_000;

export type Positions = Readonly<Record<string, { readonly x: number; readonly y: number }>>;
