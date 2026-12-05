// Narration kit for the demo specs. The narrator is NOT played in the page: a spec logs when each line begins (a cue) and waits the clip's
// length, so the screen is paced to the voice. scripts/demo_narrated_mux.mjs lays the clips on the cue times afterwards.
// Pure helpers (no playwright) are exported for node --test. Interface: demos/narration-kit.md
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { resolve } from 'node:path';
import { caption, pointAt, clearPointer, clickRipple } from './ui.mjs';
import { checkLock } from './narration-lock.mjs';

const REPO = resolve(import.meta.dirname, '../..');
export const MS_PER_CHAR = 65; // used when no clip length is known (offline dry run)
export const TAIL_MS = 400; // a breath after each line
export const GAP_MS = 700; // extra quiet after a show/point beat (with the tail: >= 1 s between lines)

// demos/<id>/narration.json: [{ id, text }, ...]; ids are file-safe and unique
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
export const loadLines = (demoId, repo = REPO) => parseLines(readFileSync(`${repo}/demos/${demoId}/narration.json`, 'utf8'));

// durations.json: { "<line id>": seconds, "_lock": sha256 }, written by scripts/demo_narration.sh next to the clips, in <case dir>/narration.
// Missing is an error on a live run (no guessed pacing); an offline fixture dry run (DEMO_FIXTURES=1) gets {} and the 65 ms/char estimate.
// Clips made under another demos/narration.lock.json are refused: the take would be paced to clips the mux will not accept.
export function loadDurations(wavDir, fixtures = process.env.DEMO_FIXTURES === '1') {
  const f = `${wavDir}/durations.json`;
  if (existsSync(f)) return checkLock(JSON.parse(readFileSync(f, 'utf8')), undefined, f);
  if (fixtures) return {};
  throw new Error(`no ${f}: run scripts/demo_narration.sh <demo id> first`);
}

// a fixture run may drive a local dev server only, never the live console (port 8900)
export const fixtureRunOk = (fixtures, consoleUrl) => {
  if (!fixtures) return false;
  const u = new URL(consoleUrl);
  return ['127.0.0.1', 'localhost'].includes(u.hostname) && u.port !== '' && u.port !== '8900';
};

// DEMO_STOP_BEFORE_YES=1: a rehearsal of a one-way-effect demo stops before the irreversible yes, so no demo caller is consumed. Default off.
// A spec calls: if (stopBeforeYes()) test.skip(true, 'stopped before the yes (DEMO_STOP_BEFORE_YES)');
export const stopBeforeYes = (env = process.env) => env.DEMO_STOP_BEFORE_YES === '1';

// seconds a line takes: the clip length if known, else a text-length estimate
export const lineSeconds = (line, durations = {}) => durations[line.id] ?? (line.text.length * MS_PER_CHAR) / 1000;

// how long to wait after a cue began so that the whole clip plus the tail has played
export const remainingMs = (seconds, elapsedMs, tailMs = TAIL_MS) => Math.max(0, Math.round(seconds * 1000 + tailMs - elapsedMs));

// the cue log: { marker: epoch ms of the sync marker, cues: [{ id, start: epoch ms }] }.
// Two-seat demos add markers: { <seat>: epoch ms } (one sync marker per browser seat), a seat on every cue, and chapters: [{ title, start, seat? }].
export function parseCueLog(text) {
  const log = JSON.parse(text);
  if (!Number.isFinite(log?.marker) || !Array.isArray(log.cues) || log.cues.some((c) => typeof c.id !== 'string' || !Number.isFinite(c.start))) throw new Error('bad cue log: want { marker, cues: [{ id, start }] }');
  if (log.markers && Object.values(log.markers).some((m) => !Number.isFinite(m))) throw new Error('bad cue log: markers must be { seat: epoch ms }');
  if (log.chapters && log.chapters.some((c) => typeof c.title !== 'string' || !Number.isFinite(c.start))) throw new Error('bad cue log: chapters must be [{ title, start }]');
  return log;
}
// seats in the order their markers were taken (the story order); [] for a one-seat log
export const seatsOf = (log) => Object.keys(log.markers ?? {});
// the sync marker of a seat (or the single marker when no seat is asked for)
export function seatMarker(log, seat) {
  if (seat === undefined) return log.marker;
  if (!Number.isFinite(log.markers?.[seat])) throw new Error(`cue log has no marker for seat "${seat}"`);
  return log.markers[seat];
}
// cue start in seconds from the marker (of the seat, if given: only that seat's cues); a cue before the marker is an error (the marker must come first)
export const cueSeconds = (log, seat) => { const m = seatMarker(log, seat); return log.cues.filter((c) => seat === undefined || c.seat === seat).map((c) => {
  if (c.start < m) throw new Error(`cue ${c.id} starts before the sync marker`);
  return { id: c.id, at: (c.start - m) / 1000 };
}); };

export const writeCueLog = (dir, log, name = 'cues.json') => writeFileSync(`${dir}/${name}`, JSON.stringify(log, null, 2));

export const MARKER_MS = 600;
export const FIRST_CUE_MS = 700; // the mux refuses a seat's first line earlier than this after its marker (scripts/demo_narrated_mux.mjs FIRST_CUE_S)
// a later seat's first line must also clear the 0.5 s cross-fade into it plus 0.1 s (FADE_PAD_S): 600 + 500 + 100, and 100 ms of margin
export const LATER_SEAT_MS = 1300;
// Flashes the 600 ms black sync marker and returns its epoch ms. A page with the audio mixer already shows one at its recorder start: that time is
// reused. Either way it returns only 700 ms after the marker began, so a first line said right after it never starts under the black (the mux
// trims the marker off, and would take the first words with it).
export async function marker(page) {
  const t = (await page.evaluate(() => window.__mix?.t0 || 0)) || await page.evaluate(() => new Promise((res) => {
    const o = document.createElement('div');
    o.style.cssText = 'position:fixed;inset:0;background:#000;z-index:2147483647';
    document.documentElement.append(o);
    requestAnimationFrame(() => { const t0 = Date.now(); setTimeout(() => { o.remove(); res(t0); }, 600); });
  }));
  const left = t + FIRST_CUE_MS - Date.now();
  if (left > 0) await page.waitForTimeout(left);
  return t;
}

// narrator(pageOrKase, lines, { page, dir, durations, wavDir, captions, seat, log })
//   seat + log: a two-seat demo makes one narrator per page, each with its seat name, all sharing one `log` (written once, as cues.json)
//   n.marker()          flash the sync marker (once, right after the first page load, before the first say). With the audio mixer, call it AFTER the
//                       mixer's recorder started (it reuses __mix.t0); the mux fails if it differs from call-audio.json t0 by more than 150 ms
//   n.say(id, opts)     log the cue, show the line's caption (if it has one), wait the clip's length; { wait: false } returns at once with .done()
//   opts.tailMs         quiet after each line (default TAIL_MS); 600 keeps a bare line >= 0.5 s from the next cue (scripts/check_demo_gaps.mjs)
//   opts.gap            quiet after each show/point beat (default GAP_MS); 0 with tailMs 1100 gives about 1.5 s between lines
//   opts.captionPos     { top } or { bottom } px: where the caption band sits (default bottom 12)
//   n.whileWaiting(id, ready) say the "still working" line only if ready is not resolved after 800 ms; returns what ready gave
//   n.clearCaption()    clear the caption before the next line (logged in log.clears for scripts/check_demo_gaps.mjs)
//   n.write()           write cues.json to the case dir (call it in `finally`)
export function narrator(target, lines, opts = {}) {
  const page = opts.page ?? target, dir = opts.dir ?? target.dir;
  const byId = new Map(lines.map((l) => [l.id, l]));
  const durations = opts.durations ?? loadDurations(opts.wavDir ?? `${dir}/narration`);
  const live = process.env.DEMO_FIXTURES !== '1';
  let pending = Promise.resolve(); // the previous line's wait: a new line starts only after it, so clips never overlap
  const log = opts.log ?? { marker: 0, cues: [] }, seat = opts.seat;
  const markerOf = () => (seat ? log.markers?.[seat] : log.marker);
  return {
    log, seat,
    async marker() {
      const later = seat && Object.keys(log.markers ?? {}).some((k) => k !== seat); // this seat fades in after another one in the joined video
      const t = await marker(page);
      if (seat) { (log.markers ??= {})[seat] = t; log.marker ||= t; } else log.marker = t;
      const left = t + LATER_SEAT_MS - Date.now();
      if (later && left > 0) await page.waitForTimeout(left);
      return t;
    },
    // a chapter starts now (cards.mjs calls this); the muxer prints its time on the final video
    chapter(title) { (log.chapters ??= []).push({ title, start: Date.now(), ...(seat && { seat }) }); },
    async say(id, { wait = true } = {}) {
      const line = byId.get(id);
      if (!line) throw new Error(`no narration line "${id}" (have: ${[...byId.keys()].join(', ')})`);
      if (!markerOf()) throw new Error('call n.marker() before the first say()');
      if (live && !(id in durations)) throw new Error(`no duration for "${id}" in durations.json (re-run scripts/demo_narration.sh)`);
      await pending;
      const start = Date.now();
      // caption, end, shows: for the stale-caption and beat checks in scripts/check_demo_gaps.mjs
      log.cues.push({ id, start, end: start + Math.round(lineSeconds(line, durations) * 1000), ...(seat && { seat }), ...(line.caption && { caption: line.caption }), ...(line.shows && { shows: line.shows }) });
      if (opts.captions !== false) await caption(page, line.caption ?? '', opts.captionPos); // no caption: clears the previous one
      const p = pending = page.waitForTimeout(remainingMs(lineSeconds(line, durations), Date.now() - start, opts.tailMs));
      const done = () => p;
      if (!wait) return { id, start, done };
      await p;
      return { id, start };
    },
    // a "still writing" line: said only if `ready` has not resolved within graceMs, so it never talks about a wait that is already over
    async whileWaiting(id, ready, { graceMs = 800 } = {}) {
      const arrived = Promise.resolve(ready).then(() => true);
      arrived.catch(() => {}); // rethrown below; this only stops an early rejection counting as unhandled
      await pending;
      if (await Promise.race([arrived, page.waitForTimeout(graceMs).then(() => false)])) return ready;
      const s = await this.say(id, { wait: false });
      const value = await ready;
      await s.done();
      return value;
    },
    // clears the caption now (the line it named is over) and logs it, so the stale-caption check counts the caption only while it was up
    async clearCaption() {
      (log.clears ??= []).push({ start: Date.now(), ...(seat && { seat }) });
      if (opts.captions !== false) await caption(page, '', opts.captionPos);
    },
    write: () => writeCueLog(dir, log),
    // one beat: the line starts, the spotlight and cursor glide to the target, the action runs, the result is held, then the line ends
    // pad: px of the cut-out around the target (default 8, or 16 for a small one); actAt: the action waits until this many ms after the line began (say the name, then click); gap: quiet after the beat (default GAP_MS)
    async show(id, target, action, { hold = 1200, glide = 700, gap = opts.gap ?? GAP_MS, actAt = 0, pad } = {}) {
      const s = await this.say(id, { wait: false });
      await pointAt(page, target, { glide, pad });
      if (action) {
        const early = actAt - (Date.now() - s.start);
        if (early > 0) await page.waitForTimeout(early);
        await clickRipple(page); await action();
      }
      await page.waitForTimeout(hold);
      await s.done();
      await clearPointer(page);
      await page.waitForTimeout(gap);
    },
    // narration that only names something: highlight it while the words play
    point(id, target, opts) { return this.show(id, target, null, opts); },
  };
}
