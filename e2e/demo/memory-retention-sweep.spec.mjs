// Demo memory-retention-sweep (PL21): facts expire after 90 days, a customer keeps at most 50, and each sweep writes one audit row with a count. Narrated, one seat: `operator`,
// a terminal drawn as a plain page (j8's pattern, e2e/demo/terminal-pb.mjs). Storyboard: demos/memory-retention-sweep/README.md. Nothing is typed on camera.
// Read only: the two limits from the code, five hermetic tests (they move a fake clock and use a temp store), then counts from the live memory.db (sqlite3 -readonly) and the live audit.jsonl.
// No container is touched and no model credit is spent. The live screens show counts and audit rows (action and count), never fact text or ids.
// Refuses without DEMO_CONFIRM=1, when a test fails, or when the live store holds a customer over 50 facts. Dry run: DEMO_FIXTURES=1 (no command runs).
// Clips: scripts/demo_narration.sh memory-retention-sweep
// UNVERIFIED until a live take: see the README.
import { test } from './lib.mjs';
import { sh, need, needEnv, play, tidy, PY } from './terminal-pb.mjs';

const ID = 'memory-retention-sweep';
const T = [
  'tests/test_memory_erasure.py::test_fact_expires_after_90_days',
  'tests/test_memory_erasure.py::test_expired_fact_is_not_served_before_the_sweep',
  'tests/test_memory_erasure.py::test_tombstone_survives_sweep',
  'tests/test_memory_layers.py::test_fact_cap_drops_oldest_within_a_tier',
  'tests/test_memory_layers.py::test_weak_tier_adds_cannot_push_out_strong_facts',
];
const DB = 'results/stack/memory/memory.db', AUDIT = 'results/stack/memory/audit.jsonl';
// a pytest -v run for the screen: its test lines and its summary line
const testLines = (out) => out.split('\n').filter((l) => /::test_\S+.*\b(PASSED|FAILED)\b/.test(l) || /^=+ .*\b\d+ (passed|failed)\b/.test(l)).join('\n');

test(`${ID} facts expire after 90 days, at most 50 per customer, shown in the audit rows`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  needEnv('DEMO_CONFIRM');
  const shots = {
    rules: sh(`${PY} -c "
from synapse.memory.app import FACT_TTL, FACTS_PER_CUSTOMER
print('a fact lives:', FACT_TTL.days, 'days from its last write')
print('facts per customer, at most:', FACTS_PER_CUSTOMER)"`, { show: '.venv/bin/python -c "\nfrom synapse.memory.app import FACT_TTL, FACTS_PER_CUSTOMER\nprint(\'a fact lives:\', FACT_TTL.days, \'days from its last write\')\nprint(\'facts per customer, at most:\', FACTS_PER_CUSTOMER)"' }),
    tests: sh(`${PY} -m pytest -v ${T.join(' ')}`, { timeout: 300000, env: { PY_COLORS: '0' }, show: `.venv/bin/python -m pytest -v \\\n  ${T.map((t) => t.replace('tests/', '')).join(' \\\n  ')}` }),
    live: sh(`sqlite3 -readonly -header -column ${DB} "select count(*) as facts, count(distinct customer_id) as customers from fact_map; select ifnull(max(n), 0) as most_for_one_customer from (select count(*) n from fact_map group by customer_id);"`),
    audit: sh(`grep memory.retention ${AUDIT} | tail -3 | cut -c1-120; echo "retention rows: $(grep -c memory.retention ${AUDIT})"`),
  };
  need(/lives: 90 days/.test(shots.rules.out) && /at most: 50$/m.test(shots.rules.out), 'the code does not say 90 days and 50 facts');
  need(shots.tests.code === 0 && /\b5 passed\b/.test(shots.tests.out), 'the five tests did not all pass');
  shots.tests.out = testLines(shots.tests.out);
  const most = Number(/most_for_one_customer\s+-+\s+(\d+)/.exec(shots.live.out)?.[1] ?? NaN);
  need(shots.live.code === 0 && most <= 50, 'the live store could not be read, or a customer holds over 50 facts');
  need(/^retention rows: \d+$/m.test(shots.audit.out) && !/fact_text|customer/.test(shots.audit.out), 'the audit screen is not rows and a count, or it shows a customer');
  for (const s of Object.values(shots)) s.out = tidy(s.out);
  await play(kase, ID, [
    { shot: shots.rules, say: [['cold', 'cmd', 800], ['title', 'cmd', 800], ['rules', 'out', 2500]] },
    { shot: { ...shots.tests, maxH: 400 }, say: [['tests', 'out', 2500], ['cap', 'out', 2500], ['tomb', 'out', 2000]], snap: '01-tests' },
    { shot: shots.live, say: [['live', 'out', 2500]], snap: '02-live' },
    { shot: { ...shots.audit, note: 'A sweep that finds nothing writes no row.' }, say: [['audit', 'out', 2500], ['rowcount', 'out', 2000], ['limits', 'note', 1500], ['close', 'note', 1500]] },
  ]);
});
