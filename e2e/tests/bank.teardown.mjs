// Runs after the live specs: leaves the bank as seed data, then keeps this run's evidence under results/e2e/runs/.
import { test, expect } from '@playwright/test';
import { statSync } from 'node:fs';
import { OUT } from '../lib/caller.mjs';
import { creds, resetBank, saveRunEvidence } from '../lib/flow.mjs';

test('bank is reset to its seed data after the run', async () => {
  await resetBank();
});

test('this run\'s evidence and logs are saved with nothing secret in them', () => {
  const { dir, hits } = saveRunEvidence(['C1001', 'C1002'].map((id) => creds(id).pin), { since: statSync(`${OUT}/run-start`).mtimeMs });
  console.log(`evidence saved to ${dir}`);
  expect(hits).toEqual([]);
});
