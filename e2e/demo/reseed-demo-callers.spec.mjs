// Demo reseed-demo-callers (PL16): scripts/demo_reseed.sh resets demo callers C2001 to C2003 and prints counts, never credentials. Narrated, one seat: `operator`, a terminal drawn as a plain page
// (j8's pattern, e2e/demo/terminal-pb.mjs). Storyboard: demos/reseed-demo-callers/README.md. Nothing is typed on camera.
// WRITES the live bank: resets C2001 to C2003 (cards, card orders), rewrites .secrets/demo/seed-callers.env (new credentials for those three), and, when a voiceprint store exists,
// re-enrols C2001 and recreates call-state (STACK_DEMO=1 scripts/stack.sh recreate callstate). C2004 to C2006 are kept. Record it AFTER the erase of C2001 to C2003 on /admin/privacy (README): erase first, then reseed.
// Backups go to $DEMO_OUT/reseed-demo-callers/backup (outside the repo) and are deleted at the end: they hold the old seed file in clear.
// Refuses without DEMO_CONFIRM=1 and DEMO_RESEED_CONFIRM=1, and when a screen would show a value from the seed file. Dry run: DEMO_FIXTURES=1 (no command runs, nothing is read).
// Clips: scripts/demo_narration.sh reseed-demo-callers
// UNVERIFIED until a live take: see the README.
import { readFileSync, rmSync, statSync } from 'node:fs';
import { test } from './lib.mjs';
import { sh, need, needEnv, needNone, play, tidy, FIXTURES, REPO } from './terminal-pb.mjs';

const ID = 'reseed-demo-callers';
const SEED = '.secrets/demo/seed-callers.env';

// the seed file is "kind<TAB>label<TAB>value" under [callers]: pins, card endings and dates of birth must never reach a screen
const secretValues = () => readFileSync(`${REPO}/${SEED}`, 'utf8').split('\n').map((l) => l.split('\t')).filter((p) => p.length === 3 && ['pin', 'card-last4', 'dob'].includes(p[0])).map((p) => p[2]);

test(`${ID} demo callers reset, credentials never printed`, async ({ kase }) => {
  test.setTimeout(30 * 60 * 1000);
  needEnv('DEMO_CONFIRM', 'DEMO_RESEED_CONFIRM');
  const BK = `${kase.dir}/backup`;
  rmSync(BK, { recursive: true, force: true });
  const shots = {};
  try {
    shots.run = sh('scripts/demo_reseed.sh', { env: { BACKUP_DIR: BK, DEMO_RESEED_CONFIRM: '1' }, timeout: 25 * 60 * 1000, show: 'DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh' });
    need(shots.run.code === 0, `the reseed exited ${shots.run.code}; a take must end done`);
    for (const k of ['1/6 backup', '2/6 seed-callers', '3/6 write seed file', '4/6 voice re-enrol', '5/6 voice consent', '6/6 verify (counts only)']) need(shots.run.out.includes(k), `step "${k}" is missing`);
    need(/^cards \[/m.test(shots.run.out) && /^card_orders \[/m.test(shots.run.out) && /^done; /m.test(shots.run.out), 'the verify counts or the done line are missing');
    shots.kinds = sh(`awk -F'\\t' 'NF==3 {print $1}' ${SEED} | sort | uniq -c`, { show: `awk -F'\\t' 'NF==3 {print $1}' ${SEED} | sort | uniq -c` });
    need(/customer-id/.test(shots.kinds.out) && /\bpin\b/.test(shots.kinds.out), 'the kinds count is wrong');
    shots.mode = sh(`stat -f '%Sp  modified %Sm' -t '%Y-%m-%d %H:%M' ${SEED}`);
    if (!FIXTURES) {
      need(shots.mode.out.startsWith('-rw-------'), 'the seed file is not mode 600');
      need(Date.now() - statSync(`${REPO}/${SEED}`).mtimeMs < 30 * 60 * 1000, 'the seed file was not rewritten in the last 30 minutes');
      const values = secretValues();
      need(values.length > 0, 'the seed file holds no pin, card ending or date of birth to check against');
      for (const s of Object.values(shots)) needNone(s.out, values, `"${s.cmd}"`);
    }
    shots.run.maxH = 440;
    for (const s of Object.values(shots)) s.out = tidy(s.out);
    await play(kase, ID, [
      { shot: shots.run, say: [['cold', 'cmd', 800], ['title', 'cmd', 800], ['run', 'cmd', 1000], ['steps', 'out', 2500], ['verify', 'out', 2500], ['nosecrets', 'out', 1500]], snap: '01-reseed' },
      { shot: shots.kinds, say: [['kinds', 'out', 2500]], snap: '02-kinds' },
      { shot: { ...shots.mode, note: 'Mode 600: this user only.' }, say: [['mode', 'out', 2500], ['limits', 'note', 1500], ['close', 'note', 1500]] },
    ]);
  } finally {
    rmSync(BK, { recursive: true, force: true });
  }
});
