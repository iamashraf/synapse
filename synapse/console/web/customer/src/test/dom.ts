/** Test helpers. `dump` serialises the whole page, attributes included, for the "nowhere on the page" sweeps. */
export const dump = (): string => new XMLSerializer().serializeToString(document.body);

export function first<T>(items: readonly T[]): T {
  const item = items[0];
  if (item === undefined) throw new Error('expected at least one match');
  return item;
}

export const stored = (area: Storage): string => JSON.stringify(Object.keys(area).map((k) => [k, area.getItem(k)]));
