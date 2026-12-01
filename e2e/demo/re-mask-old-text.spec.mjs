// Demo re-mask-old-text (PL08): stored text written before a masker fix is masked again; the dry run only counts; a second run changes nothing.
// Narrated, one seat: `operator` (terminal.mjs). Storyboard and owner steps: demos/re-mask-old-text/README.md.
// OFF CAMERA first: pl_scratch.py builds two made-up stores (call-state and memory shapes, one short PIN "482" in clear) under $DEMO_OUT/<id>/scratch.
// The real stores are never read or written. --apply refuses while call-state or memory answers on 8800/8801, so the scratch runs name two unused ports
// (CALLSTATE_PORT=18800 MEMORY_PORT=18801); the screens show them. Needs sqlite3 on the PATH.
// Refuses without DEMO_CONFIRM=1. Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (no command runs).
// Clips: scripts/demo_narration.sh re-mask-old-text. Mux: node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/re-mask-old-text-demo.mp4
import { resolve } from 'node:path';
import { test, expect, CONSOLE, FIXTURES } from './lib.mjs';
import { fixtureRunOk } from './narrate.mjs';
import { REPO, PY, sh, filmOperator } from './terminal.mjs';

const ID = 're-mask-old-text';
const SCRATCH = resolve(import.meta.dirname, 'pl_scratch.py');
const PORTS = 'CALLSTATE_PORT=18800 MEMORY_PORT=18801';

test(`${ID} old stored text masked again, safely twice`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this runs commands in DEMO_REPO and writes a scratch folder. Set DEMO_CONFIRM=1.');
  const S = `${kase.dir}/scratch`;
  if (!FIXTURES) expect(sh(`rm -rf "${S}" && ${PY} "${SCRATCH}" stores "${S}"`).code, 'the scratch stores are built').toBe(0);
  const remask = (extra, ports = '') => ({
    cmd: `${ports}${ports && ' '}python remask_stored.py --state-db state.db --memory-db memory.db${extra} | grep rows_changed`,
    run: `cd "${S}" && ${ports}${ports && ' '}${REPO}/${PY} ${REPO}/scripts/remask_stored.py --state-db state.db --memory-db memory.db${extra} | grep rows_changed` });
  const text = { cmd: 'sqlite3 memory.db "select text from checkpoints"', run: `cd "${S}" && sqlite3 memory.db "select text from checkpoints"` };
  await filmOperator(kase, ID, {
    open: { title: 'Re-mask old stored text', subtitle: 'Synapse Bank and its customers are fictional.', say: ['cold-1', 'title'] },
    close: { title: 'Re-mask old stored text', subtitle: 'Counts first, a backup before any write, and a second run changes nothing.', say: ['limits'] },
    screens: [
      { ...text, beats: [['before', '#term-cmd'], ['clear', '#term-out']], check: (r) => { expect(r.out.trim(), 'the PIN is in clear').toBe('my pin is 482'); } },
      { ...remask(''), beats: [['dry', '#term-cmd'], ['dry-n', '#term-out']], note: 'Dry run: counts only, no value, no write.',
        check: (r) => { expect(r.out, 'four rows would change').toMatch(/"rows_changed": 4/); } },
      { ...remask(' --apply --backup-dir backup', PORTS), beats: [['apply', '#term-cmd'], ['ports', '#term-cmd'], ['apply-n', '#term-out']],
        check: (r) => { expect(r.out, 'four rows changed').toMatch(/"rows_changed": 4/); } },
      { ...text, beats: [['after', '#term-out']], check: (r) => { expect(r.out.trim(), 'the PIN is masked').toBe('my pin is [number withheld]'); } },
      { ...remask(' --apply --backup-dir backup2', PORTS), beats: [['again', '#term-cmd'], ['again-n', '#term-out']],
        check: (r) => { expect(r.out, 'the second run changes nothing').toMatch(/"rows_changed": 0/); } },
    ],
  });
});
