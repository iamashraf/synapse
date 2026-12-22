// Runs before the live specs: the stack must be up, and the bank starts from seed data.
import { test, expect } from '@playwright/test';
import { writeFileSync } from 'node:fs';
import { clearSuiteMemory } from '../lib/stack.mjs';
import { OUT } from '../lib/caller.mjs';
import { resetBank, stackStatus } from '../lib/flow.mjs';

test('stack is up, then the bank and the suite\'s own memory are reset', async () => {
  const s = stackStatus();
  expect(s.ok, `run STACK_MTLS=1 scripts/stack.sh up --test first\n${s.text}`).toBe(true);
  await resetBank();
  console.log(`memory rows cleared for C1002: ${clearSuiteMemory('C1002')}`); // the memory spec's own customer, no other
  writeFileSync(`${OUT}/run-start`, ''); // its mtime tells the teardown which evidence files belong to this run
});
