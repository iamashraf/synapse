// The office-file builders of e2e/demo/kb-files.mjs, read back by the product's own parser (synapse/knowledge/docparse.py). Offline.
// Needs the repo venv (PY, default .venv/bin/python) only for the parse check; skipped when it is missing.
import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { spawnSync } from 'node:child_process';
import { makePdf, makeDocx } from '../demo/kb-files.mjs';

const ROOT = new URL('../..', import.meta.url).pathname;
const PY = process.env.DEMO_PY_ABS ?? `${ROOT}.venv/bin/python`;
const parse = (name, buf) => {
  const dir = mkdtempSync(`${tmpdir()}/kb-`), f = `${dir}/${name}`;
  writeFileSync(f, buf);
  const r = spawnSync(PY, ['-c', 'import sys; from pathlib import Path; from synapse.knowledge.docparse import parse; print(parse(Path(sys.argv[1])))', f], { cwd: ROOT, encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
  return r.stdout;
};

test('headers are the real magic bytes', () => {
  assert.equal(makePdf('A', ['b']).subarray(0, 5).toString(), '%PDF-');
  assert.equal(makeDocx('A', ['b']).subarray(0, 4).toString('hex'), '504b0304');
});
test('a PDF reads back as its title and text', { skip: !existsSync(PY) }, () => {
  const t = parse('fee-sheet.pdf', makePdf('Fee sheet', ['The fee for a paper statement is waived for customers over sixty.']));
  assert.match(t, /Fee sheet/);
  assert.match(t, /paper statement is waived/);
});
test('a DOCX reads back with its Title as the heading', { skip: !existsSync(PY) }, () => {
  const t = parse('mortgage-guide.docx', makeDocx('Mortgage guide', ['A fixed rate stays the same for the whole term.']));
  assert.match(t, /^# Mortgage guide/);
  assert.match(t, /stays the same/);
});
