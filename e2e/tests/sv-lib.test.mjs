// Supervisor-demo helpers: the guard, the id diff, and the writes log.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { guardOk, newIds, begin } from '../demo/sv-lib.mjs';

test('guard: DEMO_CONFIRM, or a local fixture run for console-only specs', () => {
  assert.equal(guardOk({ fixtures: false, consoleUrl: 'http://127.0.0.1:8900', confirm: undefined }), false);
  assert.equal(guardOk({ fixtures: false, consoleUrl: 'http://127.0.0.1:8900', confirm: '1' }), true);
  assert.equal(guardOk({ fixtures: true, consoleUrl: 'http://127.0.0.1:5174', confirm: undefined }), true);
  assert.equal(guardOk({ fixtures: true, consoleUrl: 'http://127.0.0.1:8900', confirm: undefined }), false);
  assert.equal(guardOk({ fixtures: true, consoleUrl: 'http://127.0.0.1:5174', confirm: undefined, caller: true }), false); // a caller-page spec never skips it
});

test('newIds keeps only ids that are new', () => assert.deepEqual(newIds(['a', 'b'], ['b', 'c']), ['c']));

test('begin writes an empty writes.json and a log call appends', () => {
  const dir = mkdtempSync(`${tmpdir()}/sv-`);
  const log = begin(dir, `${dir}/no-flows`);
  assert.deepEqual(JSON.parse(readFileSync(`${dir}/writes.json`, 'utf8')), []);
  log('x');
  assert.equal(JSON.parse(readFileSync(`${dir}/writes.json`, 'utf8'))[0].what, 'x');
});
