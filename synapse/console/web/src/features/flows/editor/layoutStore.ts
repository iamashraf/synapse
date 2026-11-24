import type { Layout } from './state';

/** Step positions only (owner decision 2026-11-23): no step fields, no names beyond step ids. Kept in this browser, per user, until the server can hold a layout without a new version. */
const key = (userId: string, flow: string, version: string) => `synapse.flow-layout.v1:${userId}:${flow}@${version}`;

/** The saved positions for steps that still exist, else null. Never throws. */
export function loadLayout(userId: string, flow: string, version: string, nodeIds: ReadonlySet<string>): Layout | null {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(key(userId, flow, version)) ?? 'null');
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return null;
    const layout: Record<string, { readonly x: number; readonly y: number }> = {};
    for (const [id, at] of Object.entries(parsed)) {
      if (!nodeIds.has(id) || typeof at !== 'object' || at === null) continue;
      const { x, y } = at as { x?: unknown; y?: unknown };
      if (typeof x !== 'number' || typeof y !== 'number' || !Number.isFinite(x) || !Number.isFinite(y)) return null;
      layout[id] = { x, y };
    }
    return layout;
  } catch {
    return null;
  }
}

export function saveLayout(userId: string, flow: string, version: string, layout: Layout): void {
  try {
    window.localStorage.setItem(key(userId, flow, version), JSON.stringify(layout));
  } catch {
    // Storage blocked or full: the layout is a convenience, so we go without it.
  }
}
