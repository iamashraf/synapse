// Supervisor-demo helpers: the guard, the id diff, the writes log, and a check of every narration file and spec header.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, mkdtempSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { guardOk, newIds, begin } from '../demo/sv-lib.mjs';
import { loadLines, lineSeconds } from '../demo/narrate.mjs';

const IDS = ['j1-lost-card-chat', 'j3-person-takes-over', 'j4-supervisor-shift', 'j5-answers-from-documents', 'j6-ai-limits-and-record', 'j8-trace-one-call', 'j9-everyday-requests'];
const CALLER_SPECS = [];
const MAX_S = { 'j3-person-takes-over': 360, 'j4-supervisor-shift': 480, 'j5-answers-from-documents': 360, 'j6-ai-limits-and-record': 360, 'j8-trace-one-call': 360, 'j9-everyday-requests': 420 }; // spoken seconds: the story demos cover every feature demo.md assigns them (owner rule), so they run past 3 minutes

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

for (const id of IDS) {
  test(`${id}: narration is plain, 1 to 3 minutes (story demos: up to 6 or 8), and the spec matches the folder`, () => {
    const lines = loadLines(id);
    const text = lines.map((l) => l.text).join(' ');
    const secs = lines.reduce((t, l) => t + lineSeconds(l), 0);
    assert.ok(secs >= 60 && secs <= (MAX_S[id] ?? 180), `${id}: about ${Math.round(secs)} s`);
    assert.ok(lines.every((l) => l.caption && l.caption.length <= 60), 'every line has a short caption');
    assert.doesNotMatch(text + JSON.stringify(lines), /\u2014|\u2013/, 'no dashes');
    assert.doesNotMatch(text, /\b(he|she|his|her|hers|him|man|woman|sir|madam|guys)\b/i, 'no gendered words');
    const spec = readFileSync(new URL(`../demo/${id}.spec.mjs`, import.meta.url), 'utf8');
    assert.match(spec, new RegExp(`const ID = '${id}'`));
    assert.match(spec, /^test\(`\$\{ID\} /m);
    assert.match(spec, new RegExp(CALLER_SPECS.includes(id) ? 'caller: true' : 'DEMO_CONFIRM|guard\\('));
    assert.doesNotMatch(spec, /\u2014/);
    assert.ok(existsSync(new URL(`../../demos/${id}/README.md`, import.meta.url)));
  });
}
