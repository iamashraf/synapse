// Demo prompt-cache-tools (PL20): scripts/cache_count_tokens.py counts each Claude call site's static prefix, and scripts/cache_replay.py --simulate replays a simulated cache over the current request shapes.
// Narrated, one seat: `operator`, a terminal drawn as a plain page (j8's pattern, e2e/demo/terminal-pb.mjs). Storyboard: demos/prompt-cache-tools/README.md. Nothing is typed on camera.
// SPENDS MODEL CREDIT AT ABOUT ZERO: about 15 requests to the free messages.count_tokens endpoint, through the repo's own `ant` login. It never calls messages.create. cache_replay makes no call at all.
// Writes nothing. Refuses without DEMO_CONFIRM=1 and DEMO_CREDIT_CONFIRM=1 (book the spend, README). Dry run: DEMO_FIXTURES=1 (no command runs).
// Clips: scripts/demo_narration.sh prompt-cache-tools
// UNVERIFIED until a live take: see the README.
import { test } from './lib.mjs';
import { sh, need, needEnv, play, tidy, PY } from './terminal-pb.mjs';

const ID = 'prompt-cache-tools';

test(`${ID} token count and cache replay per call`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  needEnv('DEMO_CONFIRM', 'DEMO_CREDIT_CONFIRM');
  const shots = {
    count: sh(`PYTHONPATH=. ${PY} scripts/cache_count_tokens.py`, { timeout: 300000, show: 'PYTHONPATH=. .venv/bin/python scripts/cache_count_tokens.py' }),
    replay: sh(`PYTHONPATH=. ${PY} scripts/cache_replay.py --simulate`, { show: 'PYTHONPATH=. .venv/bin/python scripts/cache_replay.py --simulate' }),
  };
  const rows = shots.count.out.trim().split('\n');
  need(shots.count.code === 0 && rows.length >= 8 && rows.every((l) => /^\S+\s+claude-\S+\s+\d+\s+(UNDER|over)\b/.test(l)), 'the count is not at least 8 rows of "<site> <model> <n> over|UNDER"');
  need(/^source: SIMULATED/m.test(shots.replay.out) && /^ALL\s/m.test(shots.replay.out), 'the replay shows no SIMULATED source line or ALL row');
  shots.count.maxH = 400;
  for (const s of Object.values(shots)) s.out = tidy(s.out);
  await play(kase, ID, [
    { shot: shots.count, say: [['cold', 'cmd', 800], ['title', 'cmd', 800], ['count', 'cmd', 1000], ['rows', 'out', 2500], ['floor', 'out', 2500], ['nodata', 'cmd', 1500]], snap: '01-count' },
    { shot: shots.replay, say: [['replay', 'cmd', 1000], ['ratio', 'out', 2500], ['simulated', 'out', 2000], ['limits', 'out', 1500], ['close', 'out', 1500]], snap: '02-replay' },
  ]);
});
