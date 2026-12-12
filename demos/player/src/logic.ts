// Pure player logic: routes, keyboard mapping, stored preferences.

export type Route = { view: 'library' } | { view: 'demo'; slug: string; t: number | null };

/** The demo's id in links (#/demo/<slug>): its file name without the folder and .mp4. */
export function slugOf(file: string): string {
  return (file.split('/').at(-1) ?? '').replace(/\.mp4$/, '');
}

/** "#/demo/<slug>?t=83" or anything else (the library). */
export function parseHash(hash: string): Route {
  const m = /^#\/demo\/([a-z0-9][a-z0-9-]*)(?:\?(.*))?$/.exec(hash);
  if (!m?.[1]) return { view: 'library' };
  const q = new URLSearchParams(m[2] ?? '');
  const t = Number(q.get('t'));
  return { view: 'demo', slug: m[1], t: q.has('t') && Number.isFinite(t) && t >= 0 ? t : null };
}

export function demoHash(slug: string, opts: { t?: number } = {}): string {
  return `#/demo/${slug}${opts.t === undefined ? '' : `?t=${String(Math.floor(opts.t))}`}`;
}

export function formatTime(s: number): string {
  const t = Math.max(0, Math.floor(s));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`;
}

export type KeyAction =
  | { kind: 'toggle' } | { kind: 'seek'; by: number } | { kind: 'volume'; by: number }
  | { kind: 'fullscreen' } | { kind: 'mute' };

/** What the focused element is, for deciding which keys it keeps for itself. */
export type Target = 'text' | 'button' | 'range' | 'select' | 'video' | 'other';

export function targetKind(el: EventTarget | null): Target {
  if (!(el instanceof HTMLElement)) return 'other';
  if (el instanceof HTMLVideoElement) return 'video';
  if (el instanceof HTMLSelectElement) return 'select';
  if (el instanceof HTMLInputElement && el.type === 'range') return el.getAttribute('aria-label') === 'Seek' ? 'other' : 'range';
  if (el instanceof HTMLInputElement) return el.type === 'checkbox' ? 'button' : 'text';
  if (el instanceof HTMLTextAreaElement || el.isContentEditable) return 'text';
  if (el instanceof HTMLButtonElement || el instanceof HTMLAnchorElement || el.getAttribute('role') === 'tab') return 'button';
  return 'other';
}

/**
 * Player shortcut for a key, or null to leave the key alone. Text fields and selects keep every key;
 * buttons keep Space and Enter; sliders and the native video keep the arrows (and the video keeps Space).
 */
export function keyAction(e: { key: string; ctrlKey: boolean; metaKey: boolean; altKey: boolean }, target: Target): KeyAction | null {
  if (e.ctrlKey || e.metaKey || e.altKey || target === 'text' || target === 'select') return null;
  const arrowsTaken = target === 'range' || target === 'video';
  switch (e.key) {
    case ' ': return target === 'button' || target === 'video' ? null : { kind: 'toggle' };
    case 'k': case 'K': return { kind: 'toggle' };
    case 'j': case 'J': return { kind: 'seek', by: -10 };
    case 'l': case 'L': return { kind: 'seek', by: 10 };
    case 'ArrowLeft': return arrowsTaken ? null : { kind: 'seek', by: -5 };
    case 'ArrowRight': return arrowsTaken ? null : { kind: 'seek', by: 5 };
    case 'ArrowUp': return arrowsTaken ? null : { kind: 'volume', by: 0.1 };
    case 'ArrowDown': return arrowsTaken ? null : { kind: 'volume', by: -0.1 };
    case 'f': case 'F': return { kind: 'fullscreen' };
    case 'm': case 'M': return { kind: 'mute' };
    default: return null;
  }
}

export const SPEEDS = [0.75, 1, 1.25, 1.5, 1.75, 2] as const;

export interface Prefs { volume: number; muted: boolean; rate: number; autoNext: boolean }
export const DEFAULT_PREFS: Prefs = { volume: 1, muted: false, rate: 1, autoNext: false };
const KEY = 'synapse-demo-player:prefs';

/** Stored preferences, checked field by field; storage may be missing or throw (private mode, file://). */
export function loadPrefs(): Prefs {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(KEY) ?? 'null');
    if (typeof raw !== 'object' || raw === null) return { ...DEFAULT_PREFS };
    const o = raw as Record<string, unknown>;
    const num = (v: unknown, lo: number, hi: number, d: number) => (typeof v === 'number' && v >= lo && v <= hi ? v : d);
    const bool = (v: unknown, d: boolean) => (typeof v === 'boolean' ? v : d);
    const rate = num(o['rate'], 0.75, 2, 1);
    return {
      volume: num(o['volume'], 0, 1, 1),
      muted: bool(o['muted'], false),
      rate: (SPEEDS as readonly number[]).includes(rate) ? rate : 1,
      autoNext: bool(o['autoNext'], false),
    };
  } catch {
    return { ...DEFAULT_PREFS };
  }
}

export function savePrefs(p: Prefs): void {
  try { localStorage.setItem(KEY, JSON.stringify(p)); } catch { /* storage blocked: the setting lasts this visit only */ }
}
