#!/usr/bin/env node
// Fails when the quiet between two narration lines of one seat is under MIN seconds (default 0.5).
// Usage: node scripts/check_demo_gaps.mjs <case dir> [min seconds]   (reads cues.json and narration/durations.json)
import { readFileSync } from 'node:fs';

export function gaps(log, durations) {
  const bySeat = {};
  for (const c of log.cues) (bySeat[c.seat ?? ''] ??= []).push(c);
  return Object.values(bySeat).flatMap((cs) => cs.slice(0, -1).map((a, i) => ({ from: a.id, to: cs[i + 1].id, gap: (cs[i + 1].start - a.start) / 1000 - durations[a.id] })));
}

if (process.argv[1] === new URL(import.meta.url).pathname) {
  const dir = process.argv[2], min = Number(process.argv[3] ?? 0.5);
  if (!dir) { console.error('usage: check_demo_gaps.mjs <case dir> [min seconds]'); process.exit(2); }
  const g = gaps(JSON.parse(readFileSync(`${dir}/cues.json`, 'utf8')), JSON.parse(readFileSync(`${dir}/narration/durations.json`, 'utf8')));
  const bad = g.filter((x) => x.gap < min);
  for (const x of bad) console.error(`gap ${x.gap.toFixed(2)} s < ${min} s: ${x.from} -> ${x.to}`);
  console.log(`${g.length} gaps, smallest ${Math.min(...g.map((x) => x.gap)).toFixed(2)} s: ${bad.length ? 'FAIL' : 'ok'}`);
  process.exit(bad.length ? 1 : 0);
}
