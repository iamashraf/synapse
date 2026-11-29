// Pre-commit check (scripts/hooks/pre-commit-demos.sh): every staged demo MP4 must be the approved take.
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { loadApproved } from './store.ts';

/** Problems for the staged demos/<slug>/<slug>-demo.mp4 files; empty when each matches its approval. */
export function stagedVideoProblems(root: string): string[] {
  const staged = execFileSync('git', ['diff', '--cached', '--name-only', '--diff-filter=AM'], { cwd: root, encoding: 'utf8' }).split('\n');
  const approved = loadApproved(root);
  const out: string[] = [];
  for (const p of staged) {
    const m = /^demos\/([a-z0-9][a-z0-9-]*)\/\1-demo\.mp4$/.exec(p);
    if (!m?.[1]) continue;
    const blob = execFileSync('git', ['cat-file', 'blob', `:${p}`], { cwd: root, maxBuffer: 256 * 1024 * 1024 });
    const sha = createHash('sha256').update(blob).digest('hex');
    const a = approved[m[1]];
    if (!a) out.push(`${p}: no approved take in results/review/approved.json`);
    else if (a.sha256 !== sha) out.push(`${p}: differs from approved take ${String(a.take)} (sha256)`);
  }
  return out;
}

if (import.meta.main) {
  const root = execFileSync('git', ['rev-parse', '--show-toplevel'], { encoding: 'utf8' }).trim();
  const problems = stagedVideoProblems(root);
  if (problems.length > 0) {
    console.error(`Blocked: a demo video must be approved in the review page first (npm run demos:review).\n  ${problems.join('\n  ')}`);
    process.exit(1);
  }
}
