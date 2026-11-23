// Narration kit for the demo specs. The narrator is NOT played in the page: a spec logs when each line begins (a cue) and waits the clip's
// length, so the screen is paced to the voice. scripts/demo_narrated_mux.mjs lays the clips on the cue times afterwards.
// Pure helpers (no playwright) are exported for node --test. Interface: docs/demo/narration-kit.md
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { resolve } from 'node:path';
import { caption } from './ui.mjs';

const REPO = resolve(import.meta.dirname, '../..');
export const MS_PER_CHAR = 65; // used when no clip length is known (offline dry run)
export const TAIL_MS = 400; // a breath after each line

// docs/demo/<id>/narration.json: [{ id, text }, ...]; ids are file-safe and unique
export function parseLines(text) {
  const lines = JSON.parse(text);
  if (!Array.isArray(lines) || !lines.length) throw new Error('narration.json must be a non-empty array of { id, text }');
  const seen = new Set();
  for (const l of lines) {
    if (!/^[a-z0-9][a-z0-9-]*$/.test(l?.id ?? '') || typeof l.text !== 'string' || !l.text.trim()) throw new Error(`bad narration line ${JSON.stringify(l)}: want { id: "a-b-1", text: "..." }`);
    if (seen.has(l.id)) throw new Error(`duplicate narration id "${l.id}"`);
    seen.add(l.id);
  }
  return lines;
}
export const loadLines = (demoId, repo = REPO) => parseLines(readFileSync(`${repo}/docs/demo/${demoId}/narration.json`, 'utf8'));

// durations.json: { "<line id>": seconds }, written by scripts/demo_narration.sh next to the clips
export const loadDurations = (dir) => (existsSync(`${dir}/durations.json`) ? JSON.parse(readFileSync(`${dir}/durations.json`, 'utf8')) : {});

// seconds a line takes: the clip length if known, else a text-length estimate
export const lineSeconds = (line, durations = {}) => durations[line.id] ?? (line.text.length * MS_PER_CHAR) / 1000;

// how long to wait after a cue began so that the whole clip plus the tail has played
export const remainingMs = (seconds, elapsedMs, tailMs = TAIL_MS) => Math.max(0, Math.round(seconds * 1000 + tailMs - elapsedMs));

// the cue log: { marker: epoch ms of the sync marker, cues: [{ id, start: epoch ms }] }
export function parseCueLog(text) {
  const log = JSON.parse(text);
  if (!Number.isFinite(log?.marker) || !Array.isArray(log.cues) || log.cues.some((c) => typeof c.id !== 'string' || !Number.isFinite(c.start))) throw new Error('bad cue log: want { marker, cues: [{ id, start }] }');
  return log;
}
// cue start in seconds from the marker; a cue before the marker is an error (the marker must come first)
export const cueSeconds = (log) => log.cues.map((c) => {
  if (c.start < log.marker) throw new Error(`cue ${c.id} starts before the sync marker`);
  return { id: c.id, at: (c.start - log.marker) / 1000 };
});

export const writeCueLog = (dir, log, name = 'cues.json') => writeFileSync(`${dir}/${name}`, JSON.stringify(log, null, 2));

// Flashes the 600 ms black sync marker and returns its epoch ms. A page with the audio mixer already shows one at its recorder start: that time is reused.
export async function marker(page) {
  const t = await page.evaluate(() => window.__mix?.t0 || 0);
  if (t) return t;
  return page.evaluate(() => new Promise((res) => {
    const o = document.createElement('div');
    o.style.cssText = 'position:fixed;inset:0;background:#000;z-index:2147483647';
    document.documentElement.append(o);
    requestAnimationFrame(() => { const t0 = Date.now(); setTimeout(() => { o.remove(); res(t0); }, 600); });
  }));
}

// narrator(pageOrKase, lines, { page, dir, durations, wavDir, captions })
//   n.marker()          flash the sync marker (once, right after the first page load, before the first say)
//   n.say(id, opts)     log the cue, show the line's caption (if it has one), wait the clip's length; { wait: false } returns at once with .done()
//   n.write()           write cues.json to the case dir (call it in `finally`)
export function narrator(target, lines, opts = {}) {
  const page = opts.page ?? target, dir = opts.dir ?? target.dir;
  const byId = new Map(lines.map((l) => [l.id, l]));
  const durations = opts.durations ?? loadDurations(opts.wavDir ?? dir);
  const log = { marker: 0, cues: [] };
  return {
    log,
    async marker() { log.marker = await marker(page); return log.marker; },
    async say(id, { wait = true } = {}) {
      const line = byId.get(id);
      if (!line) throw new Error(`no narration line "${id}" (have: ${[...byId.keys()].join(', ')})`);
      if (!log.marker) throw new Error('call n.marker() before the first say()');
      const start = Date.now();
      log.cues.push({ id, start });
      if (line.caption && opts.captions !== false) await caption(page, line.caption);
      const done = () => page.waitForTimeout(remainingMs(lineSeconds(line, durations), Date.now() - start));
      if (!wait) return { id, start, done };
      await done();
      return { id, start };
    },
    write: () => writeCueLog(dir, log),
  };
}
