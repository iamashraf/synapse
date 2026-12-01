// Demo supply-chain-checks (PL13): no credential inline in compose, secret files mode 600, the pinned downloads manifest, and the image scan reports.
// Narrated, one seat: `operator` (terminal.mjs). Storyboard and owner steps: demos/supply-chain-checks/README.md.
// Screens 1 to 3 are read only. Screen 4 reads scan reports in DEMO_SCAN_DIR (default results/stack/scans in DEMO_REPO). Reports come from scripts/scan_images.sh, which runs
// throwaway `podman run --rm` and `podman save` jobs (pinned trivy image, network for its database) and writes only its report folder. This spec runs it only with DEMO_SCAN_RUN=1
// (into $DEMO_OUT/<id>/scratch/scans); otherwise it refuses when DEMO_SCAN_DIR has no reports.
// Refuses without DEMO_CONFIRM=1. Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (no command runs).
// UNVERIFIED live: screen 4 (the scan) was not run by the authoring session; its Total: line format is trivy's.
// Clips: scripts/demo_narration.sh supply-chain-checks. Mux: node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/supply-chain-checks-demo.mp4
import { existsSync, readdirSync } from 'node:fs';
import { test, expect, CONSOLE, FIXTURES } from './lib.mjs';
import { fixtureRunOk } from './narrate.mjs';
import { REPO, PY, sh, filmOperator } from './terminal.mjs';

const ID = 'supply-chain-checks';

test(`${ID} secrets as files, pinned downloads, scanned images`, async ({ kase }) => {
  test.setTimeout(60 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this runs commands in DEMO_REPO. Set DEMO_CONFIRM=1.');
  let scans = process.env.DEMO_SCAN_DIR ?? `${REPO}/results/stack/scans`;
  if (!FIXTURES) {
    if (process.env.DEMO_SCAN_RUN === '1') {
      scans = `${kase.dir}/scratch/scans`;
      expect(sh(`SCAN_OUT="${scans}" scripts/scan_images.sh >/dev/null 2>&1; echo $?`, { timeout: 45 * 60 * 1000 }).out.trim(), 'scan_images.sh finished (exit 0 means every image was scanned)').toBe('0');
    } else if (!existsSync(scans) || !readdirSync(scans).some((f) => f.endsWith('.txt'))) throw new Error(`refused: no scan reports in ${scans}. Run scripts/scan_images.sh, or set DEMO_SCAN_RUN=1`);
  }
  const shown = scans.startsWith(REPO) ? scans.slice(REPO.length + 1) : 'scans';
  const loop = (d) => `for f in ${d}/*.txt; do printf '%-20s' "$(basename "$f" .txt)"; grep -m1 '^Total:' "$f" || echo 'no HIGH or CRITICAL findings'; done`;
  await filmOperator(kase, ID, {
    open: { title: 'Supply chain checks', subtitle: 'Names and results only. No value is printed.', say: ['cold-1', 'title'] },
    close: { title: 'Supply chain checks', subtitle: 'Not shown: a fix for a finding, or a base image update.', say: ['limits'] },
    screens: [
      { cmd: `${PY} scripts/check_compose_secrets.py; echo "exit $?"`, beats: [['inline', '#term-cmd'], ['inline-ok', '#term-out']], check: (r) => { expect(r.out, 'no inline credential').toMatch(/PASS \(none\)\nexit 0/); } },
      { cmd: `scripts/synapse doctor | grep -E 'secret.files|audit.keys|tokens'`, beats: [['files', '#term-out']], check: (r) => { expect(r.out, 'secret files mode 600').toMatch(/OK +secret\.files: all secret files present, mode 600/); } },
      { cmd: `${PY} scripts/verify_manifest.py files --strict && ${PY} scripts/verify_manifest.py approved; echo "exit $?"`, beats: [['manifest', '#term-cmd'], ['manifest-ok', '#term-out']], check: (r) => { expect(r.out.trim(), 'both checks silent and clean').toBe('exit 0'); } },
      { cmd: loop(shown), run: loop(scans), beats: [['scan', '#term-cmd'], ['scan-n', '#term-out']], check: (r) => { expect(r.out, 'one line per image').toMatch(/synapse-app/); } },
    ],
  });
});
