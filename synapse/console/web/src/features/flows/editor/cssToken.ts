/** A pixel token from the page's styles (styles/tokens.css); the number covers a page without them. */
export const cssToken = (name: string, fallback: number): number => parseFloat(getComputedStyle(document.documentElement).getPropertyValue(name)) || fallback;
/** The width where the dock and flyout fit beside the canvas (--bp-wide). */
export const bpWide = (): number => cssToken('--bp-wide', 1440);
