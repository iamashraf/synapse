// Commits approved demo takes, and pushes only when asked. Run through scripts/demos_commit.sh:
//   demos_commit.sh <slug...> | --all-approved   [--dry-run] [--yes]
//   demos_commit.sh --push                         [--dry-run] [--yes]
// A commit copies each approved take to demos/<slug>/<slug>-demo.mp4, rebuilds demos/index.html and commits
// that demo's MP4, README, GUIDE and narration plus the rebuilt page. Nothing else is staged.
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { createInterface } from 'node:readline/promises';
import { loadApproved, sha256File, SLUG, takeMp4 } from './store.ts';

export interface Plan { copies: { slug: string; take: number; from: string; to: string; sha256: string }[]; paths: string[]; refused: string[] }

const git = (root: string, args: string[]) => execFileSync('git', args, { cwd: root, encoding: 'utf8' }).trim();

/** What a commit of these demos would do, and why any of them is refused. Reads only. */
export function planCommit(root: string, slugs: string[]): Plan {
  const approved = loadApproved(root);
  const plan: Plan = { copies: [], paths: [], refused: [] };
  for (const slug of slugs) {
    const a = approved[slug];
    if (!SLUG.test(slug) || !a) { plan.refused.push(`${slug}: no approved take`); continue; }
    const from = takeMp4(root, slug, a.take);
    if (!existsSync(from)) { plan.refused.push(`${slug}: approved take ${String(a.take)} is missing (${from})`); continue; }
    if (sha256File(from) !== a.sha256) { plan.refused.push(`${slug}: take ${String(a.take)} changed after approval (sha256 differs): review it again`); continue; }
    const to = `demos/${slug}/${slug}-demo.mp4`;
    plan.copies.push({ slug, take: a.take, from, to, sha256: a.sha256 });
    plan.paths.push(to, ...['README.md', 'GUIDE.md', 'narration.json'].map((f) => `demos/${slug}/${f}`).filter((p) => existsSync(join(root, p))));
  }
  if (plan.copies.length > 0) plan.paths.push('demos/index.html', 'demos/player/assets/manifest.js');
  return plan;
}

async function confirm(question: string, yes: boolean): Promise<boolean> {
  if (yes) return true;
  if (!process.stdin.isTTY) { console.error('No terminal to ask: pass --yes to confirm.'); return false; }
  const rl = createInterface({ input: process.stdin, output: process.stdout });
  const a = await rl.question(`${question} [y/N] `);
  rl.close();
  return /^y(es)?$/i.test(a.trim());
}

function pushPlan(root: string): { branch: string; log: string } {
  const branch = git(root, ['rev-parse', '--abbrev-ref', 'HEAD']);
  let log: string;
  try { log = git(root, ['log', '--oneline', '@{u}..HEAD']) || '(nothing new: the branch matches its upstream)'; } catch { log = `(no upstream yet: the whole branch is pushed)\n${git(root, ['log', '--oneline', '-10'])}`; }
  return { branch, log };
}

export async function main(argv: string[], root = git(process.cwd(), ['rev-parse', '--show-toplevel'])): Promise<number> {
  const flags = new Set(argv.filter((a) => a.startsWith('--')));
  const unknown = [...flags].filter((f) => !['--all-approved', '--dry-run', '--yes', '--push'].includes(f));
  let slugs = argv.filter((a) => !a.startsWith('--'));
  if (unknown.length > 0 || (flags.has('--all-approved') && slugs.length > 0) || (!flags.has('--push') && !flags.has('--all-approved') && slugs.length === 0)) {
    console.error('usage: demos_commit.sh <slug...> | --all-approved [--dry-run] [--yes] [--push]\n       demos_commit.sh --push [--dry-run] [--yes]');
    return 2;
  }
  const dry = flags.has('--dry-run');
  const yes = flags.has('--yes');
  if (flags.has('--all-approved')) slugs = Object.keys(loadApproved(root)).sort();

  if (slugs.length > 0 || flags.has('--all-approved')) {
    const plan = planCommit(root, slugs);
    if (plan.refused.length > 0) { console.error(`Refused, nothing changed:\n  ${plan.refused.join('\n  ')}`); return 1; }
    if (plan.copies.length === 0) { console.log('No approved takes to commit.'); }
    else {
      console.log('Will copy:');
      for (const c of plan.copies) console.log(`  results/review/${c.slug}/take-${String(c.take)}.mp4 -> ${c.to}  (sha256 ${c.sha256.slice(0, 12)})`);
      console.log(`Will commit these paths only:\n  ${plan.paths.join('\n  ')}`);
      if (dry) { console.log('Dry run: nothing copied, staged or committed.'); }
      else {
        if (git(root, ['diff', '--cached', '--name-only'])) { console.error('Something is already staged. Commit or unstage it first, so this commit holds only the approved demos.'); return 1; }
        for (const c of plan.copies) copyFileSync(c.from, join(root, c.to));
        execFileSync(process.execPath, [join(import.meta.dirname, '../scripts/build-manifest.ts'), join(root, 'demos')], { cwd: root, stdio: 'inherit' });
        git(root, ['add', '--', ...plan.paths]);
        const guard = join(root, 'scripts/check_demo_assets.py');
        if (existsSync(guard)) {
          try { execFileSync('python3', [guard], { cwd: root, stdio: 'inherit' }); } catch {
            console.error('The demo asset guard failed: nothing committed, the files stay staged for a look.');
            return 1;
          }
        }
        console.log(git(root, ['diff', '--cached', '--stat']));
        if (!(await confirm('Commit these files?', yes))) {
          git(root, ['restore', '--staged', '--', ...plan.paths]);
          console.log('Not committed. The files are unstaged; the copied MP4s stay in the working tree.');
          return 1;
        }
        git(root, ['commit', '-q', '-m', `demos: approved takes for ${plan.copies.map((c) => c.slug).join(', ')}`, '--', ...plan.paths]);
        console.log(`Committed ${git(root, ['rev-parse', '--short', 'HEAD'])}. Not pushed.`);
      }
    }
  }

  if (flags.has('--push')) {
    const { branch, log } = pushPlan(root);
    console.log(`Push ${branch} to origin. Commits:\n${log}`);
    if (dry) { console.log('Dry run: nothing pushed.'); return 0; }
    if (!(await confirm(`Push ${branch} to origin now?`, yes))) { console.log('Not pushed.'); return 1; }
    execFileSync('git', ['push', 'origin', branch], { cwd: root, stdio: 'inherit' });
  }
  return 0;
}

if (import.meta.main) process.exit(await main(process.argv.slice(2)));
