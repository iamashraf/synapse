/** px per rem as a media query reads it: the browser's default text size (`medium`), not the root's. */
const mediaRem = (): number => {
  const probe = document.createElement('span');
  probe.style.fontSize = 'medium';
  document.body.append(probe);
  const px = parseFloat(getComputedStyle(probe).fontSize);
  probe.remove();
  return px || 16;
};

/** A length token from the page's styles (styles/tokens.css), in px: a rem size scales with the root text size. The number covers a page without them. */
export const cssToken = (name: string, fallback: number, rem: () => number = () => parseFloat(getComputedStyle(document.documentElement).fontSize) || 16): number => {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const n = parseFloat(value);
  if (!n) return fallback;
  return value.endsWith('rem') ? n * rem() : n;
};
/** A breakpoint token in px, resolved like the media queries that mirror it. */
export const bpToken = (name: string, fallback: number): number => cssToken(name, fallback, mediaRem);
/** The width where the dock and flyout fit beside the canvas (--bp-wide). */
export const bpWide = (): number => bpToken('--bp-wide', 1440);
