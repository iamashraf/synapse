/** A length token from the page's styles (styles/tokens.css) in px; a rem token follows the text size. The number covers a page without them. */
export const cssToken = (name: string, fallback: number): number => {
  const root = getComputedStyle(document.documentElement);
  const raw = root.getPropertyValue(name).trim();
  const n = parseFloat(raw);
  if (Number.isNaN(n) || n === 0) return fallback;
  return /r?em$/.test(raw) ? n * (parseFloat(root.fontSize) || 16) : n;
};
/** The width where the dock and flyout fit beside the canvas (--bp-wide). */
export const bpWide = (): number => cssToken('--bp-wide', 1440);
