// Runs before the live specs: the stack must be up, and the bank starts from seed data.
import { test, expect } from '@playwright/test';
import { resetBank, stackStatus } from '../lib/flow.mjs';

test('stack is up, then the bank is reset to its seed data', async () => {
  const s = stackStatus();
  expect(s.ok, `run scripts/stack.sh up first\n${s.text}`).toBe(true);
  await resetBank();
});
