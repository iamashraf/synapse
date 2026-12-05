#!/usr/bin/env node
// Fails when the quiet between two narration lines of one seat is under MIN seconds (default 0.5), or under 1.0 s between two cold-open lines
// (the lines before the seat's first chapter). Also reports every narration-free stretch over 3 s (a chapter shows no card, so nothing is discounted),
// and every caption left on screen over 10 s (a caption stays until the next cue of its seat, a chapter start or a logged clear).
// A spec that logs beats ({ beats: { <seat>: [...] }, clips: { <seat>: [...] } } in cues.json) also fails on an unnarrated or out-of-window change
// (e2e/demo/beats.mjs) and on anything clipped.
// Usage: node scripts/check_demo_gaps.mjs <case dir> [min seconds]   (reads cues.json and narration/durations.json)
import { readFileSync } from 'node:fs';
import { matchBeats } from '../e2e/demo/beats.mjs';

export function gaps(log, durations) {
  const bySeat = {};
  for (const c of log.cues) (bySeat[c.seat ?? ''] ??= []).push(c);
  return Object.values(bySeat).flatMap((cs) => cs.slice(0, -1).map((a, i) => ({ from: a.id, to: cs[i + 1].id, gap: (cs[i + 1].start - a.start) / 1000 - durations[a.id] })));
}

export const COLD_MIN = 1.0, FREE_MAX = 3;

// ids of the cold-open lines: cues of a seat that start before that seat's first chapter
export function coldIds(log) {
  const first = {};
  for (const c of log.chapters ?? []) first[c.seat ?? ''] = Math.min(first[c.seat ?? ''] ?? Infinity, c.start);
  return new Set(log.cues.filter((c) => c.start < (first[c.seat ?? ''] ?? -Infinity)).map((c) => c.id));
}

// narration-free seconds between the end of a line and the next cue of the same seat
export function silences(log, durations) {
  const bySeat = {};
  for (const c of log.cues) (bySeat[c.seat ?? ''] ??= []).push(c);
  return Object.values(bySeat).flatMap((cs) => cs.slice(0, -1).map((a, i) => ({ from: a.id, to: cs[i + 1].id, free: (cs[i + 1].start - a.start) / 1000 - durations[a.id] })));
}

export const CAPTION_MAX = 10;
// seconds each logged caption stays on screen: from its cue to the next cue, chapter start or logged clear (n.clearCaption) of the same seat (the last one: none, the end card holds it)
export function captionSpans(log) {
  const bySeat = {};
  for (const c of log.cues) (bySeat[c.seat ?? ''] ??= []).push(c);
  return Object.entries(bySeat).flatMap(([seat, cs]) => cs.slice(0, -1).flatMap((a, i) => {
    if (!a.caption) return [];
    const ends = [...(log.chapters ?? []), ...(log.clears ?? [])].filter((c) => (c.seat ?? '') === seat && c.start > a.start).map((c) => c.start);
    return [{ id: a.id, caption: a.caption, on: (Math.min(cs[i + 1].start, ...ends) - a.start) / 1000 }];
  }));
}

if (process.argv[1] === new URL(import.meta.url).pathname) {
  const dir = process.argv[2], min = Number(process.argv[3] ?? 0.5);
  if (!dir) { console.error('usage: check_demo_gaps.mjs <case dir> [min seconds]'); process.exit(2); }
  const log = JSON.parse(readFileSync(`${dir}/cues.json`, 'utf8')), durations = JSON.parse(readFileSync(`${dir}/narration/durations.json`, 'utf8'));
  const g = gaps(log, durations), cold = coldIds(log);
  const bad = g.filter((x) => x.gap < min), badCold = g.filter((x) => cold.has(x.from) && cold.has(x.to) && x.gap < COLD_MIN);
  for (const x of bad) console.error(`gap ${x.gap.toFixed(2)} s < ${min} s: ${x.from} -> ${x.to}`);
  for (const x of badCold) console.error(`cold-open gap ${x.gap.toFixed(2)} s < ${COLD_MIN} s: ${x.from} -> ${x.to}`);
  const long = silences(log, durations).filter((x) => x.free > FREE_MAX);
  for (const x of long) console.log(`narration-free ${x.free.toFixed(1)} s (> ${FREE_MAX} s): ${x.from} -> ${x.to}`);
  const stale = captionSpans(log).filter((x) => x.on > CAPTION_MAX);
  for (const x of stale) console.log(`caption on screen ${x.on.toFixed(1)} s (> ${CAPTION_MAX} s): ${x.id} "${x.caption}"`);
  const coldGaps = g.filter((x) => cold.has(x.from) && cold.has(x.to)).map((x) => x.gap);
  console.log(`${g.length} gaps, smallest ${Math.min(...g.map((x) => x.gap)).toFixed(2)} s; cold-open smallest ${coldGaps.length ? Math.min(...coldGaps).toFixed(2) : 'n/a'} s; ${long.length} stretches over ${FREE_MAX} s; ${stale.length} captions over ${CAPTION_MAX} s: ${bad.length || badCold.length ? 'FAIL' : 'ok'}`);
  const seats = Object.entries(log.beats ?? {});
  const matched = seats.flatMap(([seat, beats]) => matchBeats(beats, log.cues.filter((c) => c.seat === seat)).map((m) => ({ ...m, seat })));
  for (const m of matched.filter((x) => x.cue)) console.log(`${m.seat} ${((m.beat.t - log.markers[m.seat]) / 1000).toFixed(1)} s ${m.beat.kind} "${m.beat.text.slice(0, 50)}": ${m.cue} ${m.lag.toFixed(1)} s`);
  const unsaid = matched.filter((x) => x.problem).map((x) => `${x.seat}: ${x.problem}`);
  const cut = Object.entries(log.clips ?? {}).flatMap(([seat, cs]) => cs.map((c) => `${seat}: clipped ${c.what} at ${((c.t - log.markers[seat]) / 1000).toFixed(1)} s`));
  for (const p of [...unsaid, ...cut]) console.error(p);
  if (seats.length) console.log(`${seats.reduce((n, [, b]) => n + b.length, 0)} visible changes, ${unsaid.length} not narrated in time, ${cut.length} clipped: ${unsaid.length || cut.length ? 'FAIL' : 'ok'}`);
  process.exit(bad.length || badCold.length || unsaid.length || cut.length ? 1 : 0);
}
