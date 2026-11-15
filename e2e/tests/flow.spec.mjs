// Piece 4b Task 12 specs for the declared call flow. [offline] tests read only repo files and run with no stack.
// [live] tests need the running stack (and a stack window from synapse-be), so each is test.fixme until a live window runs it.
// The main line is no longer the 4b-era v001: the bound version is read from flows/entrypoints.json, never hard-coded.
import { test, expect } from '@playwright/test';
import { existsSync, readFileSync } from 'node:fs';
import { ROOT } from '../lib/caller.mjs';

const entry = JSON.parse(readFileSync(`${ROOT}/flows/entrypoints.json`, 'utf8'));
const flowText = (line) => readFileSync(`${ROOT}/flows/${entry.lines[line].flow}/${entry.lines[line].version}.yaml`, 'utf8');

test('[offline] main line is bound to a main_line flow that carries the lost-card steps', () => {
  const main = entry.lines[entry.default];
  expect(main.flow).toBe('main_line');
  expect(existsSync(`${ROOT}/flows/main_line/${main.version}.yaml`)).toBe(true);
  const text = flowText(entry.default);
  expect(text).toMatch(/^  lost_card:\n    type: agent/m);
  expect(text).toMatch(/^  freeze_confirm:\n    type: confirm/m);
});

test('[offline] the second line uses another flow than main', () => {
  expect(entry.lines.lost_card.flow).not.toBe(entry.lines.main.flow);
  expect(existsSync(`${ROOT}/flows/${entry.lines.lost_card.flow}/${entry.lines.lost_card.version}.yaml`)).toBe(true);
});

test('[offline] an unknown line is not in the entrypoints', () => {
  expect(entry.lines['no_such_line']).toBeUndefined();
});

test('[offline] every bound line points at a flow version file that exists', () => {
  for (const [name, l] of Object.entries(entry.lines))
    expect(existsSync(`${ROOT}/flows/${l.flow}/${l.version}.yaml`), `${name} -> ${l.flow}@${l.version}`).toBe(true);
});

// --- live: need the stack; marked, not run offline
test('[live] unknown line gets 503', async () => { test.fixme(true, 'live: needs a stack window'); });
test('[live] publish mid-call does not change the call', async () => { test.fixme(true, 'live: needs a stack window'); });
test('[live] rollback rebinds and the next call gets the old version', async () => { test.fixme(true, 'live: needs a stack window'); });
test('[live] editing a flow file keeps serving the snapshot, then restore', async () => { test.fixme(true, 'live: needs a stack window'); });
test('[live] caller talks over the greeting and the position is unchanged', async () => { test.fixme(true, 'live: needs a stack window'); });
test('[live] a silent caller reaches the timeout with a short-timeout flow', async () => { test.fixme(true, 'live: needs a stack window'); });
test('[live] freeze no then other card', async () => { test.fixme(true, 'live: needs a stack window'); });
test('[live] freeze confirm never sticks for 120 seconds', async () => { test.fixme(true, 'live: needs a stack window'); });
test('[live] lost-card call on the LangGraph engine matches the direct engine', async () => { test.fixme(true, 'live: needs a stack window and FLOW_ENGINE=langgraph'); });
