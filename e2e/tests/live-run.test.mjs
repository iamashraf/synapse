// Offline checks of the live-run runner (no stack, no spend): node --test e2e/tests/live-run.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { APPROVED_CAP_USD, BATCHES, fakeDriver, resolveCap, runPlan } from '../lib/live-run.mjs';

const plan = (names) => names.map((n) => BATCHES[n]);
const base = { calls: 10, capUsd: 20, load: 1, slowS: 2, estCallUsd: 0.4 };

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
  const r = await runPlan({ ...base, spent: 19.8, batches: plan(['engine-direct']), driver: d });
  assert.equal(d.started, 0);
  assert.equal(r.aborted.reason, 'spend-cap');
});

test('cap above the approved value needs the explicit flag', () => {
  assert.equal(resolveCap(undefined, false), APPROVED_CAP_USD);
  assert.equal(APPROVED_CAP_USD, 20);
  assert.equal(resolveCap(3, false), 3);
  assert.throws(() => resolveCap(21, false), /approved/);
  assert.equal(resolveCap(21, true), 21);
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
  assert.ok(r.spend.usd > 0 && r.spend.capUsd === 20 && !r.aborted);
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

// ---- r2: the spend guard fails closed (c0 MUSTs 1-3 and the --live SHOULD) ----
import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, writeFileSync, readdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const CLI = fileURLToPath(new URL('../live-run.mjs', import.meta.url));
// PATH has only node's dir: podman cannot be found, so no test can reach a stack or a paid call. LIVE_RUN_TEST_DRIVER swaps in offline fakes.
const cli = (args, { file, driver } = {}) => spawnSync(process.execPath, [CLI, ...args], { encoding: 'utf8',
  env: { PATH: dirname(process.execPath), HOME: tmpdir(), ...(file ? { SYNAPSE_LIVE_SPEND_FILE: file } : {}), ...(driver ? { LIVE_RUN_TEST_DRIVER: driver } : {}) } });
const tmpSpend = (content) => { const d = mkdtempSync(join(tmpdir(), 'spend-')); const f = join(d, 'spend.json'); if (content !== undefined) writeFileSync(f, content); return f; };
const usd = (f) => Math.round(JSON.parse(readFileSync(f, 'utf8')).usd * 1e6) / 1e6;
const LIVE = ['--live', '--batches', 'engine-direct,engine-langgraph', '--calls', '10'];
const throwing = (extra = {}) => ({ ...fakeDriver({ cost: 0.5 }), async runCall() { throw Object.assign(new Error('first-speech exit 1'), extra); } });

test('MUST1: any throw from a call books the estimate and persists before rethrowing', async () => {
  const saved = [];
  await assert.rejects(runPlan({ ...base, estCallUsd: 0.7, batches: plan(['engine-direct']), driver: throwing(), onSpend: (u) => saved.push(u) }), /exit 1/);
  assert.equal(saved.at(-1), 0.7, 'estimate booked on the throw');
});

test('MUST1: the estimate is reserved on disk before the call starts (a kill mid-call keeps it)', async () => {
  const saved = [];
  const d = { ...fakeDriver({ cost: 0.1 }), async runCall(b, s) { assert.equal(saved.at(-1), 0.4, 'reserved before the call'); return fakeDriver({ cost: 0.1 }).runCall(b, s); } };
  await runPlan({ ...base, calls: 1, batches: plan(['engine-direct']), driver: d, onSpend: (u) => saved.push(u) });
  assert.ok(Math.abs(saved.at(-1) - 0.1) < 1e-9, 'actual cost replaces the reservation');
});

test('MUST1: a persist failure stops the run', async () => {
  const d = fakeDriver({ cost: 0.1 });
  await assert.rejects(runPlan({ ...base, batches: plan(['engine-direct']), driver: d, onSpend: () => { throw new Error('disk full'); } }), /disk full/);
  assert.equal(d.started, 0);
});

for (const [name, over] of [['est NaN', { estCallUsd: NaN }], ['est negative', { estCallUsd: -1 }], ['est 0', { estCallUsd: 0 }], ['est Infinity', { estCallUsd: Infinity }], ['est string', { estCallUsd: '0.4' }],
  ['spent NaN', { spent: NaN }], ['spent negative', { spent: -100 }], ['spent undefined-like string', { spent: 'x' }], ['spent Infinity', { spent: Infinity }], ['cap NaN', { capUsd: NaN }], ['cap Infinity', { capUsd: Infinity }]]) {
  test(`MUST2: runPlan refuses ${name} and makes no call`, async () => {
    const d = fakeDriver({ cost: 0.1 });
    await assert.rejects(runPlan({ ...base, batches: plan(['engine-direct']), driver: d, ...over }), /finite|positive|number/i);
    assert.equal(d.started, 0);
  });
}

for (const bad of [NaN, -5, Infinity, '0.1']) {
  test(`MUST2: a parsed call cost of ${String(bad)} books the estimate and stops the run`, async () => {
    const d = fakeDriver({ cost: bad });
    const r = await runPlan({ ...base, batches: plan(['engine-direct']), driver: d });
    assert.equal(d.started, 1);
    assert.equal(r.aborted.reason, 'bad-cost');
    assert.equal(r.spend.usd, 0.4);
    assert.equal(r.overall, 'inconclusive');
  });
}

test('MUST2: CLI refuses a bad --est-call-usd and --cap', () => {
  for (const a of [['--est-call-usd', 'abc'], ['--est-call-usd', '-1'], ['--est-call-usd', '0'], ['--est-call-usd', 'Infinity'], ['--cap', 'NaN']]) {
    const f = tmpSpend('{"usd":0}');
    const r = cli([...LIVE, ...a], { file: f, driver: 'fake' });
    assert.equal(r.status, 2, a.join(' '));
    assert.equal(usd(f), 0, 'nothing spent');
  }
});

test('MUST2: CLI refuses spend file contents that are not a finite number >= 0', () => {
  for (const c of ['{}', '{"usd":"x"}', '{"usd":-1}', '{"usd":null}', '{"usd":1e999}', '[]', 'null', '{"usd":0.1']) {
    const f = tmpSpend(c);
    const r = cli(LIVE, { file: f, driver: 'fake' });
    assert.equal(r.status, 2, c);
    assert.equal(readFileSync(f, 'utf8'), c, 'file left untouched');
  }
});

test('MUST3: spend file path must be absolute, and the default is under the home config dir, not the checkout', () => {
  const r = spawnSync(process.execPath, [CLI, ...LIVE], { encoding: 'utf8', env: { PATH: dirname(process.execPath), HOME: mkdtempSync(join(tmpdir(), 'home-')), SYNAPSE_LIVE_SPEND_FILE: 'relative/spend.json', LIVE_RUN_TEST_DRIVER: 'fake' } });
  assert.equal(r.status, 2); assert.match(r.stderr, /absolute/);
  const home = mkdtempSync(join(tmpdir(), 'home-'));
  const r2 = spawnSync(process.execPath, [CLI, ...LIVE, '--init-spend'], { encoding: 'utf8', env: { PATH: dirname(process.execPath), HOME: home, LIVE_RUN_TEST_DRIVER: 'fake' } });
  assert.equal(r2.status, 0, r2.stderr);
  assert.equal(usd(join(home, '.config/synapse/live-run/spend.json')), 1);
});

test('MUST3: a missing spend file refuses, and --init-spend creates it with 0 once (never resets an existing file)', () => {
  const f = tmpSpend();
  const r = cli(LIVE, { file: f, driver: 'fake' });
  assert.equal(r.status, 2); assert.match(r.stderr, /init-spend/); assert.equal(existsSync(f), false);
  const r2 = cli([...LIVE, '--init-spend'], { file: f, driver: 'fake' });
  assert.equal(r2.status, 0, r2.stderr); assert.equal(usd(f), 1);
  const r3 = cli([...LIVE, '--init-spend'], { file: f, driver: 'fake' }); // existing total 1.5 must carry on, not reset
  assert.equal(r3.status, 0); assert.equal(usd(f), 2);
});

test('MUST3: a lock held by another runner refuses; the lock is released when the run ends', () => {
  const f = tmpSpend('{"usd":0}');
  writeFileSync(`${f}.lock`, '12345');
  const r = cli(LIVE, { file: f, driver: 'fake' });
  assert.equal(r.status, 2); assert.match(r.stderr, /lock/); assert.equal(usd(f), 0);
  const g = tmpSpend('{"usd":0}');
  assert.equal(cli(LIVE, { file: g, driver: 'fake' }).status, 0);
  assert.equal(existsSync(`${g}.lock`), false, 'released');
  assert.equal(cli(LIVE, { file: g, driver: 'fake' }).status, 0, 'second run after the first works');
});

test('MUST3: the lock is released after a refusal or a throw too', () => {
  const f = tmpSpend('{"usd":0}');
  const r = cli(LIVE, { file: f, driver: 'throw' });
  assert.equal(r.status, 2);
  assert.equal(existsSync(`${f}.lock`), false);
});

test('MUST3: writes are atomic (no tmp file left, file always parses)', () => {
  const f = tmpSpend('{"usd":0}');
  cli(LIVE, { file: f, driver: 'fake' });
  assert.deepEqual(readdirSync(dirname(f)).sort(), ['spend.json']);
});

test('MUST1 (CLI): a throwing call leaves the estimate booked in the spend file', () => {
  const f = tmpSpend('{"usd":1}');
  const r = cli([...LIVE, '--est-call-usd', '0.7'], { file: f, driver: 'throw' });
  assert.equal(r.status, 2);
  assert.ok(Math.abs(usd(f) - 1.7) < 1e-9, String(usd(f)));
});

test('--live: without it the run is dry, never touches the spend file and never needs a lock', () => {
  const f = tmpSpend('garbage');
  const r = cli(['--batches', 'engine-direct,engine-langgraph', '--calls', '10'], { file: f });
  assert.equal(r.status, 0, r.stderr);
  assert.equal(readFileSync(f, 'utf8'), 'garbage');
  assert.match(r.stdout, /dry/i);
  assert.equal(cli(['--live', '--dry-run', '--batches', 'engine-direct'], { file: f }).status, 2, 'conflicting flags refused');
});
