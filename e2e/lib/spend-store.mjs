// The one persistent spend total for live runs: absolute path, validated, atomic writes, one runner at a time (O_EXCL lock).
import { closeSync, existsSync, mkdirSync, openSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, isAbsolute } from 'node:path';

export const okUsd = (x) => typeof x === 'number' && Number.isFinite(x) && x >= 0;

export function spendPath(env = process.env) {
  const p = env.SYNAPSE_LIVE_SPEND_FILE || `${homedir()}/.config/synapse/live-run/spend.json`;
  if (!isAbsolute(p)) throw new Error(`SYNAPSE_LIVE_SPEND_FILE must be an absolute path, got ${p}`);
  return p;
}

export function writeSpend(path, usd) {
  if (!okUsd(usd)) throw new Error(`refusing to persist spend ${usd}`);
  const tmp = `${path}.${process.pid}.tmp`;
  writeFileSync(tmp, JSON.stringify({ usd })); renameSync(tmp, path);
}

// Takes the lock, then reads the total. Missing file: refuse unless init (explicit first init writes 0). Corrupt or invalid: refuse.
// Returns { spent, release }. The lock lives for the whole run, so two runners can never both pass the cap.
export function openSpend(path, { init = false } = {}) {
  mkdirSync(dirname(path), { recursive: true });
  const lock = `${path}.lock`;
  let fd;
  try { fd = openSync(lock, 'wx'); } catch (e) { throw new Error(`spend lock ${lock} is held (another runner, or a crashed one: owner removes it): ${e.code}`); }
  const release = () => { try { closeSync(fd); } catch {} try { unlinkSync(lock); } catch {} };
  try {
    writeFileSync(fd, String(process.pid));
    if (!existsSync(path)) {
      if (!init) throw new Error(`spend file ${path} is missing: refusing (pass --init-spend only for the very first run, with the owner's say)`);
      writeSpend(path, 0);
    }
    let usd; try { usd = JSON.parse(readFileSync(path, 'utf8')).usd; } catch (e) { throw new Error(`spend file ${path} is unreadable: ${e.message}`); }
    if (!okUsd(usd)) throw new Error(`spend file ${path} has an invalid total (${usd}): refusing`);
    return { spent: usd, release };
  } catch (e) { release(); throw e; }
}
