// Runs after the live specs: leaves the bank as seed data.
import { test } from '@playwright/test';
import { resetBank } from '../lib/flow.mjs';

test('bank is reset to its seed data after the run', async () => {
  await resetBank();
});
