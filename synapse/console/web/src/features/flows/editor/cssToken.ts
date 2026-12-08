/** A length token from the page's styles (styles/tokens.css), in px: a rem token scales with the root font size. The number covers a page without them. */
export const cssToken = (name: string, fallback: number): number => {
  const root = getComputedStyle(document.documentElement);
  const value = root.getPropertyValue(name).trim();
  const n = parseFloat(value);
  if (!n) return fallback;
  return value.endsWith('rem') ? n * (parseFloat(root.fontSize) || 16) : n;
};
/** The width where the dock and flyout fit beside the canvas (--bp-wide). */
export const bpWide = (): number => cssToken('--bp-wide', 1440);
