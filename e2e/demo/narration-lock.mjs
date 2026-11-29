// The narrator's locked settings (demos/narration.lock.json): voice, loudness and encode. scripts/demo_narration.sh stamps the lock's
// sha256 into durations.json as "_lock"; clips made under another lock are refused, so a take never mixes two voices or two loudness targets.
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { resolve } from 'node:path';

export const LOCK_PATH = resolve(import.meta.dirname, '../../demos/narration.lock.json');
export const LOCK_KEY = '_lock'; // a line id can never start with "_" (parseLines), so it cannot collide
export const loadLock = (path = LOCK_PATH) => JSON.parse(readFileSync(path, 'utf8'));
export const lockSha = (path = LOCK_PATH) => createHash('sha256').update(readFileSync(path)).digest('hex');

// durations.json made under the current lock, else an error naming the fix
export function checkLock(durations, sha = lockSha(), where = 'durations.json') {
  const got = durations?.[LOCK_KEY];
  if (got !== sha) throw new Error(`${where} was made under ${got ? `lock ${got.slice(0, 12)}` : 'no lock'}, the current lock is ${sha.slice(0, 12)}: re-run scripts/demo_narration.sh <demo id>`);
  return durations;
}

// the MP4 comment tag naming the encode profile: Opus is VBR, so the file's average bitrate cannot show its target; scripts/check_demo_assets.py reads this
export const encodeTag = (e) => ['narration-lock encode', e.codec, e.bitrate, e.application ?? '-', e.rate, e.channels].join(' ');
// ffmpeg audio encode args for a profile of the lock (encode, or encode_fallback_aac with aac), with the profile's tag
export function encodeArgs(lock = loadLock(), aac = false) {
  const e = aac ? lock.encode_fallback_aac : lock.encode;
  return ['-c:a', e.codec, '-b:a', e.bitrate, ...(e.application ? ['-application', e.application] : []), '-ar', String(e.rate), '-ac', String(e.channels), '-metadata', `comment=${encodeTag(e)}`];
}
