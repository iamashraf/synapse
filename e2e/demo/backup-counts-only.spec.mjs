// Demo backup-counts-only (PL15): scripts/backup.sh takes a backup of every store and prints names and statuses, never content. Narrated, one seat: `operator`, a terminal drawn as a plain page
// (j8's pattern, e2e/demo/terminal-pb.mjs). Storyboard: demos/backup-counts-only/README.md. Nothing is typed on camera.
// Read only on the stack (the script mounts volumes :ro in throwaway containers, --network none). It writes one backup into $DEMO_OUT/backup-counts-only/backups, a scratch BACKUP_ROOT of its own,
// so no real backup is pruned. No Langfuse dump (BACKUP_LANGFUSE stays unset: Langfuse is shared with sibling project). The scratch folder is deleted at the end: a backup holds personal data.
// Refuses without DEMO_CONFIRM=1, and when any store is not ok. Dry run: DEMO_FIXTURES=1 (no command runs).
// Clips: scripts/demo_narration.sh backup-counts-only   Mux: see the README.
// UNVERIFIED until a live take: see the README.
import { rmSync } from 'node:fs';
import { test } from './lib.mjs';
import { sh, need, needEnv, play, tidy, FIXTURES } from './terminal-pb.mjs';

const ID = 'backup-counts-only';

test(`${ID} a backup of every store that prints counts, never data`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  needEnv('DEMO_CONFIRM');
  const BR = `${kase.dir}/backups`;
  rmSync(BR, { recursive: true, force: true });
  const env = { BACKUP_ROOT: BR };
  const shots = {};
  try {
    // off camera, in order; the same commands as shown
    shots.run = sh('scripts/backup.sh', { env, timeout: 600000, show: 'scripts/backup.sh' });
    need(shots.run.code === 0, `the backup exited ${shots.run.code}; a take must show every store ok`);
    const lines = shots.run.out.trim().split('\n');
    need(lines.every((l) => /^[a-z-]+ (ok|absent)$/.test(l) || /^audit (callstate|studio) ok$/.test(l) || /^backup ok: /.test(l)), 'a line is not "<store> ok|absent", "audit <log> ok" or "backup ok"');
    need(lines.at(-1).startsWith('backup ok: '), 'the last line is not "backup ok"');
    const dir = FIXTURES ? '<dry run>' : lines.at(-1).slice('backup ok: '.length);
    need(dir.startsWith(BR), 'the backup did not land in the scratch folder');
    shots.manifest = sh(`jq -c 'to_entries[]' ${dir}/manifest.json | fold -w 100`, { show: "jq -c 'to_entries[]' <new folder>/manifest.json" });
    need(/"key":"status","value":"ok"/.test(shots.manifest.out) && /"key":"langfuse","value":"skipped"/.test(shots.manifest.out), 'the manifest is not ok with Langfuse skipped');
    shots.counts = sh(`cd ${dir} && find . -type f | sed 's|^\\./||; s|/.*$||' | sort | uniq -c`, { show: 'find <new folder> -type f, counted by store' });
    need(shots.counts.out.trim().split('\n').length >= 6, 'fewer than 6 stores hold files');
    shots.private = sh(`ls -A ${dir}; stat -f '%Sp  %N' ${dir} ${dir}/manifest.json | sed 's|${dir}|<new folder>|'`, { show: 'ls -A <new folder>; stat <folder> <manifest>' });
    need(!/^\.(secrets|pki|env)$/m.test(shots.private.out) && /^drwx------/m.test(shots.private.out), 'the folder holds a credential folder, or is not mode 700');
    for (const s of Object.values(shots)) s.cmd = s.cmd.replaceAll(dir, '<new folder>');
    shots.run.out = shots.run.out.replaceAll(dir, '<new folder>');
    for (const s of Object.values(shots)) s.out = tidy(s.out);
    await play(kase, ID, [
      { shot: shots.run, say: [['cold', 'cmd', 800], ['title', 'cmd', 800], ['run', 'cmd', 1000], ['stores', 'out', 2000], ['audit', 'out', 1500], ['done', 'out', 1500]], snap: '01-backup' },
      { shot: shots.manifest, say: [['manifest', 'out', 2500]] },
      { shot: shots.counts, say: [['counts', 'out', 2500]], snap: '02-counts' },
      { shot: { ...shots.private, note: 'Mode 700. No .secrets, .pki or .env.' }, say: [['private', 'out', 2500], ['limits', 'note', 1500], ['close', 'note', 1500]] },
    ]);
  } finally {
    rmSync(BR, { recursive: true, force: true }); // erased people's text stays in a backup until it is deleted
  }
});
