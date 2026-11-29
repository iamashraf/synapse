// Pure functions behind build-manifest.ts: README, demo.md and narration.json to manifest fields.
import type { Chapter, Cue, Demo } from '../src/types.ts';

export interface NarrationLine { id: string; text: string; caption?: string; start?: number }

/** "2:56" or "1:02:03" to seconds; null if it is not a time. */
export function parseTime(s: string): number | null {
  const m = /^(?:(\d+):)?(\d{1,2}):(\d{2})$/.exec(s.trim());
  if (!m) return null;
  return Number(m[1] ?? 0) * 3600 + Number(m[2]) * 60 + Number(m[3]);
}

/** Markdown inline syntax to plain text: links keep their label, code and emphasis lose their marks. */
export function plain(s: string): string {
  return s.replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/[`*_]/g, '').replace(/\s+/g, ' ').trim();
}

export function readmeTitle(md: string, slug: string): string {
  const h = /^# (.+)$/m.exec(md)?.[1]?.trim() ?? slug;
  const t = h.startsWith(`${slug}:`) ? h.slice(slug.length + 1).trim() : h;
  if (t !== slug) return capitalize(plain(t));
  return capitalize(slug.replace(/-/g, ' '));
}

const capitalize = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** The README's first plain paragraph (not the status quote), cut to its first sentence. */
export function readmePromise(md: string): string {
  for (const para of md.split(/\n\s*\n/)) {
    const p = para.trim();
    if (!p || /^[#>|`-]/.test(p)) continue;
    const text = plain(p);
    return /^.+?[.!?](?=\s|$)/.exec(text)?.[0] ?? text;
  }
  return '';
}

/** The first m:ss in the status quote or the first paragraph, e.g. "take 2, 2:56, 1.8 MB". */
export function readmeDuration(md: string): number | null {
  const head = md.split(/\n## /)[0] ?? '';
  for (const m of head.matchAll(/(?<![\d:])(\d{1,2}:\d{2})(?![\d:])/g)) {
    const t = parseTime(m[1] ?? '');
    if (t !== null) return t;
  }
  return null;
}

function tableRows(block: string): string[][] {
  return block.split('\n').filter((l) => l.trim().startsWith('|'))
    .map((l) => l.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim()));
}

/** Rows with a time from the first README table with "Time" and "Chapter" columns (found by header name). */
export function readmeChapters(md: string): Chapter[] {
  for (const block of md.match(/(?:^\|.*(?:\n|$))+/gm) ?? []) {
    const [header, , ...rows] = tableRows(block);
    if (!header) continue;
    const ti = header.findIndex((h) => /^time$/i.test(h));
    const ci = header.findIndex((h) => /^chapter$/i.test(h));
    if (ti >= 0 && ci >= 0) return chapterRows(rows, ti, ci);
  }
  return [];
}

function chapterRows(rows: string[][], ti: number, ci: number): Chapter[] {
  const out: Chapter[] = [];
  for (const r of rows) {
    const start = parseTime(r[ti] ?? '');
    const title = plain(r[ci] ?? '');
    if (start !== null && title) out.push({ title, start });
  }
  return out.sort((a, b) => a.start - b.start);
}

/** Demo slugs in the order of demo.md's "## Demos" table. */
export function demoOrder(demoMd: string): string[] {
  const sec = /^## Demos\s*$([\s\S]*?)(?=^## )/m.exec(demoMd)?.[1] ?? '';
  return [...sec.matchAll(/\]\(([a-z0-9-]+)\/GUIDE\.md\)/g)].map((m) => m[1] ?? '').filter((s, i, a) => s && a.indexOf(s) === i);
}

/**
 * Area of each demo: the "### X. Title" feature section of demo.md that links it most often.
 * A tie goes to the earlier section.
 */
export function demoAreas(demoMd: string): Map<string, string> {
  const counts = new Map<string, Map<string, number>>();
  const areaOrder: string[] = [];
  const feat = /^## Features\s*$([\s\S]*?)(?=^## )/m.exec(demoMd)?.[1] ?? '';
  for (const part of feat.split(/^### /m).slice(1)) {
    const title = /^[A-Z]\.\s*(.+)$/m.exec(part)?.[1]?.trim();
    if (!title) continue;
    areaOrder.push(title);
    for (const m of part.matchAll(/\]\(([a-z0-9-]+)\/GUIDE\.md\)/g)) {
      const slug = m[1] ?? '';
      const c = counts.get(slug) ?? new Map<string, number>();
      c.set(title, (c.get(title) ?? 0) + 1);
      counts.set(slug, c);
    }
  }
  const out = new Map<string, string>();
  for (const [slug, c] of counts) {
    let best = '';
    for (const a of areaOrder) if ((c.get(a) ?? 0) > (c.get(best) ?? 0)) best = a;
    out.set(slug, best);
  }
  return out;
}

export function areaList(demoMd: string): string[] {
  const feat = /^## Features\s*$([\s\S]*?)(?=^## )/m.exec(demoMd)?.[1] ?? '';
  return [...feat.matchAll(/^### [A-Z]\.\s*(.+)$/gm)].map((m) => (m[1] ?? '').trim());
}

const MS_PER_CHAR = 65; // the narration kit's fixture estimate of speech length
const GAP_S = 1.1; // the kit's default quiet between lines (0.4 s tail + 0.7 s gap)

/**
 * Caption cues for the narration. Uses each line's `start` when every line has one.
 * Otherwise spreads the lines over the video by text length, scaled to fit the duration.
 * shortcut: estimated times drift a few seconds; upgrade by writing the mux's cue times into narration.json.
 */
export function captionCues(lines: NarrationLine[], duration: number | null): { cues: Cue[]; timing: Demo['captionTiming'] } {
  if (lines.length > 0 && lines.every((l) => typeof l.start === 'number')) {
    const cues = lines.map((l, i) => ({ id: l.id, text: l.text, start: l.start ?? 0, end: lines[i + 1]?.start ?? duration ?? (l.start ?? 0) + 5 }));
    return { cues, timing: 'cue' };
  }
  if (!duration || lines.length === 0) return { cues: [], timing: 'none' };
  const speech = lines.map((l) => (l.text.length * MS_PER_CHAR) / 1000);
  const total = speech.reduce((a, s) => a + s + GAP_S, 0);
  const k = duration / total;
  let t = 0;
  const cues = lines.map((l, i) => {
    const s = speech[i] ?? 0;
    const cue = { id: l.id, text: l.text, start: round(t), end: round(t + (s + GAP_S) * k) };
    t += (s + GAP_S) * k;
    return cue;
  });
  return { cues, timing: 'estimated' };
}

const round = (n: number) => Math.round(n * 100) / 100;

export function parseNarration(json: string): NarrationLine[] {
  const data: unknown = JSON.parse(json);
  if (!Array.isArray(data)) throw new Error('narration.json is not a list');
  return data.map((x: unknown, i) => {
    if (typeof x !== 'object' || x === null) throw new Error(`line ${i} is not an object`);
    const o = x as Record<string, unknown>;
    if (typeof o['id'] !== 'string' || typeof o['text'] !== 'string') throw new Error(`line ${i} needs id and text`);
    const line: NarrationLine = { id: o['id'], text: o['text'] };
    if (typeof o['caption'] === 'string') line.caption = o['caption'];
    if (typeof o['start'] === 'number') line.start = o['start'];
    return line;
  });
}
