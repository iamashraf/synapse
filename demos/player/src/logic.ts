// Pure player logic: routes, caption and chapter lookup, keyboard mapping, stored preferences.
import type { Chapter, Cue } from './types.ts';

export type Tab = 'chapters' | 'transcript' | 'guide';
export type Route = { view: 'library' } | { view: 'demo'; slug: string; t: number | null; tab: Tab | null };

/** "#/demo/<slug>?t=83&tab=guide" or anything else (the library). */
export function parseHash(hash: string): Route {
  const m = /^#\/demo\/([a-z0-9][a-z0-9-]*)(?:\?(.*))?$/.exec(hash);
  if (!m?.[1]) return { view: 'library' };
  const q = new URLSearchParams(m[2] ?? '');
  const t = Number(q.get('t'));
  const tab = q.get('tab');
  return { view: 'demo', slug: m[1], t: q.has('t') && Number.isFinite(t) && t >= 0 ? t : null, tab: tab === 'chapters' || tab === 'transcript' || tab === 'guide' ? tab : null };
}

export function demoHash(slug: string, opts: { t?: number; tab?: Tab } = {}): string {
  const q = new URLSearchParams();
  if (opts.t !== undefined) q.set('t', String(Math.floor(opts.t)));
  if (opts.tab) q.set('tab', opts.tab);
  const s = q.toString();
  return `#/demo/${slug}${s ? `?${s}` : ''}`;
}

/** The cue playing at time t, or null between and outside cues. */
export function activeCue(cues: Cue[], t: number): Cue | null {
  return cues.find((c) => t >= c.start && t < c.end) ?? null;
}

/** Index of the chapter that contains t: the last one starting at or before t, or -1. */
export function activeChapter(chapters: Chapter[], t: number): number {
  let i = -1;
  chapters.forEach((c, k) => { if (c.start <= t) i = k; });
  return i;
}

export function formatTime(s: number): string {
  const t = Math.max(0, Math.floor(s));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`;
}

export type KeyAction =
  | { kind: 'toggle' } | { kind: 'seek'; by: number } | { kind: 'volume'; by: number }
  | { kind: 'fullscreen' } | { kind: 'captions' } | { kind: 'mute' };

/** What the focused element is, for deciding which keys it keeps for itself. */
export type Target = 'text' | 'button' | 'range' | 'select' | 'video' | 'other';

export function targetKind(el: EventTarget | null): Target {
  if (!(el instanceof HTMLElement)) return 'other';
  if (el instanceof HTMLVideoElement) return 'video';
  if (el instanceof HTMLSelectElement) return 'select';
  // The seek slider's own arrow step is 0.1 s, so the player takes its keys (5 s); the volume slider keeps its arrows.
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
    case 'c': case 'C': return { kind: 'captions' };
    case 'm': case 'M': return { kind: 'mute' };
    default: return null;
  }
}

export const SPEEDS = [0.75, 1, 1.25, 1.5, 1.75, 2] as const;

export interface Prefs { volume: number; muted: boolean; rate: number; captions: boolean; autoNext: boolean }
export const DEFAULT_PREFS: Prefs = { volume: 1, muted: false, rate: 1, captions: true, autoNext: false };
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
      captions: bool(o['captions'], true),
      autoNext: bool(o['autoNext'], false),
    };
  } catch {
    return { ...DEFAULT_PREFS };
  }
}

export function savePrefs(p: Prefs): void {
  try { localStorage.setItem(KEY, JSON.stringify(p)); } catch { /* storage blocked: the setting lasts this visit only */ }
}
