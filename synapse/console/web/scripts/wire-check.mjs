// The console's real parsers on JSON saved from a REAL gateway. Run: WIRE_DIR=<folder> npm run wire-check
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { parseCallDetail, parseCallList, parseHealth, parseMe } from '../src/api/schemas.ts';
import { httpError } from '../src/api/client.ts';
import { ShapeError } from '../src/api/validate.ts';
import { parseLiveEvent } from '../src/live/events.ts';

const typeOf = (value) => (value === null ? 'null' : Array.isArray(value) ? 'array' : typeof value);

/** The type found at a ShapeError path such as `$.items[0].id`. */
function receivedAt(data, path) {
  let here = data;
  for (const [, key, index] of path.matchAll(/\.([^.[]+)|\[(\d+)\]/g)) {
    if (typeof here !== 'object' || here === null) return 'missing';
    here = here[key ?? index];
  }
  return here === undefined ? 'missing' : typeOf(here);
}

function checkSse(data) {
  if (typeof data !== 'object' || data === null || typeof data.event !== 'string') throw new ShapeError('$.event', 'string');
  if (parseLiveEvent(data.event, JSON.stringify(data.data)) === undefined) {
    throw new Error(`parseLiveEvent returned undefined for "${data.event}" (unknown event name or a payload the parser refuses)`);
  }
}

function checkError(status, data) {
  const err = httpError('wire-check', status, data);
  for (const [name, got] of [['code', err.code], ['message', err.serverMessage], ['ref', err.ref]]) {
    if (got === undefined) throw new ShapeError(`$.error.${name}`, 'string');
  }
}

/** The parser drops a bad row and counts it. A row with a null id is the gateway's known malformed row; any other dropped row is shape drift, so it fails. */
function checkCallList(data) {
  const { dropped } = parseCallList(data);
  const nulled = data.items.filter((row) => row !== null && typeof row === 'object' && row.id === null).length;
  if (dropped > nulled) throw new Error(`${String(dropped - nulled)} call row(s) the parser dropped as a bad shape`);
}

function checkerFor(name) {
  if (name === 'me.json') return (data) => parseMe(data);
  if (name === 'health.json') return (data) => parseHealth(data);
  if (name === 'calls.json') return checkCallList;
  if (/^call-[0-9a-f]{32}\.json$/.test(name)) return (data) => parseCallDetail(data);
  if (/^sse-.+\.json$/.test(name)) return checkSse;
  const error = /^error-(\d{3})-.+\.json$/.exec(name);
  if (error) return (data) => checkError(Number(error[1]), data);
  return undefined;
}

/** Returns { lines, failed, checked, skipped }. Throws when there is nothing to check. */
export function checkDir(dir) {
  if (!dir) throw new Error('WIRE_DIR is not set: point it at the folder the preflight saved');
  const names = readdirSync(dir).filter((name) => name.endsWith('.json')).sort();
  if (names.length === 0) throw new Error(`no .json files in ${dir}`);
  const lines = [];
  let failed = 0;
  let checked = 0;
  let skipped = 0;
  for (const name of names) {
    const check = checkerFor(name);
    if (!check) {
      skipped++;
      lines.push(`not checked ${name}`);
      continue;
    }
    checked++;
    let data;
    try {
      data = JSON.parse(readFileSync(join(dir, name), 'utf8'));
      check(data);
      lines.push(`OK ${name}`);
    } catch (error) {
      failed++;
      const why =
        error instanceof ShapeError ? `${error.path}: expected ${error.expected}, got ${receivedAt(data, error.path)}` : error instanceof Error ? error.message : String(error);
      lines.push(`FAIL ${name}: ${why}`);
    }
  }
  lines.push(`wire-check: ${String(checked)} checked, ${String(failed)} failed, ${String(skipped)} not checked`);
  return { lines, failed, checked, skipped };
}
