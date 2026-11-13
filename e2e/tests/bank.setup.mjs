// Runs before the live specs: the stack must be up, and the bank starts from seed data.
import { test, expect } from '@playwright/test';
import { writeFileSync } from 'node:fs';
import { OUT } from '../lib/caller.mjs';
import { resetBank, stackStatus } from '../lib/flow.mjs';

test('stack is up, then the bank is reset to its seed data', async () => {
  const s = stackStatus();
  expect(s.ok, `run scripts/stack.sh up first\n${s.text}`).toBe(true);
  await resetBank();
  writeFileSync(`${OUT}/run-start`, ''); // its mtime tells the teardown which evidence files belong to this run
});
