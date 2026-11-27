import { test } from 'node:test';
import assert from 'node:assert/strict';
import { STARTER, endState, sameShape, pickRollback, pickFlowWithVersions, J7_STARTER, J7_ADDED, j7EndState } from '../demo/flows-graph.mjs';

test('the starter is not changed by building an end state', () => {
  const before = JSON.stringify(STARTER);
  for (const d of ['05', '06', '07']) endState(d);
  assert.equal(JSON.stringify(STARTER), before);
});
test('shape ignores order and sees every edit', () => {
  const rev = { ...STARTER, nodes: [...STARTER.nodes].reverse(), edges: [...STARTER.edges].reverse() };
  assert.ok(sameShape(STARTER, rev));
  for (const d of ['05', '06', '07']) assert.ok(!sameShape(STARTER, endState(d)), d);
});
test('every edge ends at a step', () => {
  for (const g of [STARTER, endState('05'), endState('06'), endState('07')]) {
    const ids = new Set(g.nodes.map((n) => n.id));
    assert.ok(ids.has(g.start));
    for (const e of g.edges) assert.ok(ids.has(e.from) && ids.has(e.to), `${e.from} ${e.event} ${e.to}`);
  }
});
test('pickRollback returns the newest older bindable version, never a newer one', () => {
  const v = (version, state) => ({ version, state });
  assert.equal(pickRollback([v('v001', 'retired'), v('v002', 'retired'), v('v003', 'candidate'), v('v004', 'active')], 'v004'), 'v002');
  assert.equal(pickRollback([v('v001', 'active'), v('v002', 'candidate')], 'v001'), null);
  assert.equal(pickRollback([v('v001', 'active'), v('v002', 'retired')], 'v001'), null);
});
test('pickFlowWithVersions needs two versions', () => {
  const f = (name, n) => ({ name, versions: Array.from({ length: n }, (_, i) => i) });
  assert.equal(pickFlowWithVersions([f('a', 1), f('b', 3), f('c', 2)]).name, 'b');
  assert.equal(pickFlowWithVersions([f('a', 1)]), undefined);
  assert.equal(pickFlowWithVersions([f('demo_x', 9), f('a', 2)]).name, 'a');
});
test('j7 uses its own flow and its end state adds one escalate step reached by the timeout', () => {
  assert.ok(!J7_STARTER.flow.startsWith('demo_'));
  const before = JSON.stringify(J7_STARTER), end = j7EndState();
  assert.equal(JSON.stringify(J7_STARTER), before);
  assert.ok(!sameShape(J7_STARTER, end));
  assert.match(J7_ADDED, /^[a-z][a-z0-9_]{0,23}$/); // the server's step id rule
  assert.deepEqual(end.edges.find((e) => e.from === 'help' && e.event === 'timeout'), { from: 'help', event: 'timeout', to: J7_ADDED });
  for (const g of [J7_STARTER, end]) {
    const ids = new Set(g.nodes.map((n) => n.id));
    for (const e of g.edges) assert.ok(ids.has(e.from) && ids.has(e.to));
  }
});
