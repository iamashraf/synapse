// Offline checks of the parity runner's core (no stack, no spend): node --test e2e/tests/parity.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { CAP_USD, SCENARIOS, compareRuns, fakeParityDriver, flowPath, guard, reportMd, toolActions } from '../lib/parity.mjs';

const both = async (opts = {}) => { const mk = fakeParityDriver(opts); const run = async (e) => Object.fromEntries(await Promise.all(Object.keys(SCENARIOS).map(async (n) => [n, await mk(n, e)]))); return [await run('direct'), await run('langgraph')]; };

test('five scenarios, and two identical passes match', async () => {
  assert.equal(Object.keys(SCENARIOS).length, 5);
  const [a, b] = await both();
  const r = compareRuns(a, b);
  assert.equal(r.overall, 'pass');
  assert.ok(Object.values(r.scenarios).every((s) => s.status === 'match'));
});

test('a different flow path, tool call, hold or hang is a mismatch', async () => {
  const [a, b] = await both({ differ: 'handoff' });
  assert.equal(compareRuns(a, b).scenarios.handoff.status, 'mismatch');
  const [c, d] = await both();
  d.content.tools.push(['request_freeze', 'allowed']);
  assert.match(compareRuns(c, d).scenarios.content.hard[0], /tool calls differ/);
  const [e, f] = await both();
  f.content.flow.push({ step: 'front', event: 'graph_mismatch', via: 'hold' });
  f.content.turns[0].hang = true;
  assert.equal(compareRuns(e, f).scenarios.content.hard.length, 2);
});

test('a pass with a missing call, or a latency over the limit, does not pass', async () => {
  const [a, b] = await both();
  delete b.handoff;
  assert.equal(compareRuns(a, b).scenarios.handoff.status, 'missing');
  const [c] = await both(), [, slow] = await both({ gap: 1.2 });
  const r = compareRuns(c, slow);
  assert.equal(r.latency.status, 'over');
  assert.equal(r.overall, 'fail');
});

test('the guard stops before the call that passes the 2 USD cap, and a bad cost throws', () => {
  assert.equal(guard({ spent: 1.8, est: 0.2 }).ok, true);
  assert.equal(guard({ spent: 1.81, est: 0.2 }).ok, false);
  assert.throws(() => guard({ spent: NaN }));
  assert.equal(CAP_USD, 2);
});

test('the report names every scenario', async () => {
  const [a, b] = await both();
  const md = reportMd(compareRuns(a, b));
  assert.ok(Object.keys(SCENARIOS).every((n) => md.includes(`| ${n} |`)) && md.includes('Overall: **pass**'));
});

test('log and audit readers keep one call, in order, and never a caller word', () => {
  const logs = ['x call A: flow lost_card_line@v002 step front event start via start', 'call B: flow f@v step s event e via deliver', 'call A: flow lost_card_line@v002 step lost_card event handoff_lost_card via observed'];
  assert.deepEqual(flowPath(logs, 'A').map((f) => f.step), ['front', 'lost_card']);
  const wrapped = ['{"service":"agent","message":"call A: flow f@v step s event e via hold"}'];
  assert.equal(flowPath(wrapped, 'A')[0].via, 'hold');
  const rows = [{ call_id: 'A', action: 'verify', outcome: 'allowed', pin: '0000' }, { call_id: 'B', action: 'x', outcome: 'allowed' }, { call_id: 'A', action: 'flow_store', outcome: 'loaded' }];
  assert.deepEqual(toolActions(rows, 'A'), [['verify', 'allowed']]);
});
