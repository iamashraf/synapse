// Offline checks of the live-run runner (no stack, no spend): node --test e2e/tests/live-run.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { APPROVED_CAP_USD, BATCHES, fakeDriver, resolveCap, runPlan } from '../lib/live-run.mjs';

const plan = (names) => names.map((n) => BATCHES[n]);
const base = { calls: 10, capUsd: 8, load: 1, slowS: 2, estCallUsd: 0.4 };

test('guard aborts before the call that would pass the cap, and never starts it', async () => {
  const d = fakeDriver({ cost: 0.5 });
  const r = await runPlan({ ...base, capUsd: 2, batches: plan(['engine-direct']), driver: d });
  assert.equal(d.started, 4, '4 calls reach exactly 2.0; a 5th would pass the cap');
  assert.ok(r.spend.usd <= 2);
  assert.equal(r.aborted.reason, 'spend-cap');
  assert.equal(r.overall, 'inconclusive');
});

test('an unknown call cost counts as the estimate (fails closed)', async () => {
  const d = fakeDriver({ cost: null });
  const r = await runPlan({ ...base, capUsd: 1, estCallUsd: 0.4, batches: plan(['engine-direct']), driver: d });
  assert.equal(d.started, 2);
  assert.ok(r.spend.usd <= 1);
});

test('earlier spend (a spend file) counts against the cap', async () => {
  const d = fakeDriver({ cost: 0.1 });
  const r = await runPlan({ ...base, spent: 7.8, batches: plan(['engine-direct']), driver: d });
  assert.equal(d.started, 0);
  assert.equal(r.aborted.reason, 'spend-cap');
});

test('cap above the approved value needs the explicit flag', () => {
  assert.equal(resolveCap(undefined, false), APPROVED_CAP_USD);
  assert.equal(resolveCap(3, false), 3);
  assert.throws(() => resolveCap(20, false), /approved/);
  assert.equal(resolveCap(20, true), 20);
  assert.throws(() => resolveCap(-1, false));
});

test('refuses to start on a busy host, before any call', async () => {
  const d = fakeDriver({});
  await assert.rejects(runPlan({ ...base, load: 9, batches: plan(['engine-direct']), driver: d }), /load/);
  assert.equal(d.started, 0);
});

test('a batch whose stack env does not match its label is not run', async () => {
  const d = fakeDriver({ env: { FLOW_ENGINE: 'direct' } });
  const r = await runPlan({ ...base, batches: plan(['engine-langgraph']), driver: d });
  assert.equal(d.started, 0);
  assert.equal(r.aborted.reason, 'env-mismatch');
});

test('dry run: full report with every T8 and W5 metric, and no call text', async () => {
  const d = fakeDriver({ leakText: true, cost: 0.05 });
  const r = await runPlan({ ...base, batches: plan(['filler-before', 'filler-after', 'endpoint-fixed', 'endpoint-dynamic', 'engine-direct', 'engine-langgraph']), driver: d });
  for (const b of Object.values(r.batches)) {
    for (const k of ['greeting', 'content', 'tool', 'slow']) assert.ok('p50' in b.summary[k] && 'p95' in b.summary[k], k);
    assert.ok('hangs' in b.summary && 'cutIns' in b.summary);
  }
  assert.ok(r.compare.filler.checks.length && r.compare.endpointing.checks.length);
  assert.equal(r.engineDelta.limitMs, 50);
  assert.equal(typeof r.engineDelta.medianMs, 'number');
  assert.ok(r.spend.usd > 0 && r.spend.capUsd === 8 && !r.aborted);
  assert.doesNotMatch(JSON.stringify(r), /SECRET-CALLER-WORDS/);
});

test('engine delta: langgraph 80 ms slower fails the +50 ms limit, 20 ms passes; labels are not swapped', async () => {
  const run = async (lg) => (await runPlan({ ...base, batches: plan(['engine-direct', 'engine-langgraph']),
    driver: fakeDriver({ gap: (b) => (b.engine === 'langgraph' ? 1.0 + lg : 1.0) }) })).engineDelta;
  const slow = await run(0.08), ok = await run(0.02), faster = await run(-0.2);
  assert.equal(slow.status, 'fail'); assert.ok(Math.abs(slow.medianMs - 80) < 1);
  assert.equal(ok.status, 'pass'); assert.ok(Math.abs(ok.medianMs - 20) < 1);
  assert.equal(faster.status, 'pass'); assert.ok(faster.medianMs < 0);
});
