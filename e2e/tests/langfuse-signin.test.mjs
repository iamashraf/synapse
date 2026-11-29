// Offline check of the shared Langfuse sign-in (no stack): node --test e2e/tests/langfuse-signin.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { PASSWORD_INPUT, signInLangfuse } from '../demo/langfuse.mjs';

test('the password field is the input, never getByLabel (which also matches "Show password")', async () => {
  const file = join(mkdtempSync(join(tmpdir(), 'lf-')), 'pw');
  writeFileSync(file, 'secret-value\n');
  const calls = [];
  let url = 'https://x/auth/sign-in';
  const el = (name) => ({ fill: async (v) => calls.push([name, v]), click: async () => { url = 'https://x/'; } });
  const page = {
    goto: async () => {}, url: () => url,
    getByLabel: (label) => { assert.equal(label, 'Email', 'only Email may use a label'); return el('email'); },
    getByRole: () => el('button'),
    locator: (sel) => { assert.equal(sel, PASSWORD_INPUT); return el('password'); },
  };
  const expect = Object.assign(() => ({ toHaveAttribute: async () => {} }), { poll: (f) => ({ toBe: async (v) => assert.equal(await f(), v) }) });
  await signInLangfuse(page, expect, { base: 'https://x', user: 'a@b', passwordFile: file });
  assert.deepEqual(calls, [['email', 'a@b'], ['password', 'secret-value']]);
  assert.equal(PASSWORD_INPUT, 'input[type=password]');
});
