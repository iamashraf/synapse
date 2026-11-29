// Local review state for candidate demo takes. Everything lives under results/review/ (gitignored):
//   <slug>/take-<n>.mp4 and take-<n>.json   staged by stage.ts
//   <slug>/rejected.json                    { "<n>": { note, rejectedAt } }
//   approved.json                           { "<slug>": { take, sha256, size, duration, note, checklist, approvedAt } }
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import type { Cue } from '../src/types.ts';

export const SLUG = /^[a-z0-9][a-z0-9-]*$/;
export const CHECKLIST = ['Voice is clear', 'No overlapping lines', 'Narration matches the screen', 'Nothing secret on screen', 'Loudness is fine'] as const;

export interface TakeInfo {
  slug: string; take: number; file: string; size: number; sha256: string; duration: number | null;
  lufs: number | null; specCommit: string | null; recordedAt: string; captions: Cue[];
}
export interface Approval { take: number; sha256: string; size: number; duration: number | null; note: string; checklist: string[]; approvedAt: string }
export type Status = 'pending' | 'approved' | 'rejected';
export interface TakeRow extends TakeInfo { status: Status; note: string }

export const reviewDir = (root: string) => join(root, 'results/review');
export const takeMp4 = (root: string, slug: string, take: number) => join(reviewDir(root), slug, `take-${String(take)}.mp4`);

export function sha256File(file: string): string {
  return createHash('sha256').update(readFileSync(file)).digest('hex');
}

function readJson<T>(file: string, fallback: T): T {
  try { return JSON.parse(readFileSync(file, 'utf8')) as T; } catch { return fallback; }
}

/** Write via a temp file and rename, so a crash never leaves half a JSON file. */
function writeJson(file: string, data: unknown): void {
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(`${file}.tmp`, `${JSON.stringify(data, null, 1)}\n`);
  renameSync(`${file}.tmp`, file);
}

export const loadApproved = (root: string) => readJson<Record<string, Approval>>(join(reviewDir(root), 'approved.json'), {});
const rejectedFile = (root: string, slug: string) => join(reviewDir(root), slug, 'rejected.json');
const loadRejected = (root: string, slug: string) => readJson<Record<string, { note: string; rejectedAt: string }>>(rejectedFile(root, slug), {});

/** Every staged take that has both its MP4 and its JSON, newest take first within a demo. */
export function listTakes(root: string): TakeRow[] {
  const dir = reviewDir(root);
  if (!existsSync(dir)) return [];
  const approved = loadApproved(root);
  const rows: TakeRow[] = [];
  for (const slug of readdirSync(dir).filter((s) => SLUG.test(s)).sort()) {
    const rejected = loadRejected(root, slug);
    for (const f of readdirSync(join(dir, slug))) {
      const m = /^take-(\d+)\.json$/.exec(f);
      if (!m || !existsSync(takeMp4(root, slug, Number(m[1])))) continue;
      const info = readJson<TakeInfo | null>(join(dir, slug, f), null);
      if (info?.slug !== slug || info.take !== Number(m[1])) continue;
      const a = approved[slug];
      const isApproved = a?.take === info.take && a.sha256 === info.sha256;
      const r = rejected[String(info.take)];
      rows.push({ ...info, status: isApproved ? 'approved' : r ? 'rejected' : 'pending', note: isApproved ? a.note : r?.note ?? '' });
    }
  }
  return rows.sort((x, y) => x.slug.localeCompare(y.slug) || y.take - x.take);
}

/** Marks a take ready to commit. The file's hash must still equal the one recorded when it was staged. */
export function approve(root: string, slug: string, take: number, note: string, checklist: string[]): Approval {
  const row = listTakes(root).find((t) => t.slug === slug && t.take === take);
  if (!row) throw new Error('no such take');
  const sha = sha256File(takeMp4(root, slug, take));
  if (sha !== row.sha256) throw new Error('the take changed after it was staged: stage it again');
  const approval: Approval = {
    take, sha256: sha, size: row.size, duration: row.duration, note,
    checklist: checklist.filter((c) => (CHECKLIST as readonly string[]).includes(c)), approvedAt: new Date().toISOString(),
  };
  writeJson(join(reviewDir(root), 'approved.json'), { ...loadApproved(root), [slug]: approval });
  const { [String(take)]: wasRejected, ...stillRejected } = loadRejected(root, slug);
  if (wasRejected) writeJson(rejectedFile(root, slug), stillRejected);
  return approval;
}

/** Marks a take rejected. Withdraws its approval if it had one. Changes nothing tracked. */
export function reject(root: string, slug: string, take: number, note: string): void {
  if (!listTakes(root).some((t) => t.slug === slug && t.take === take)) throw new Error('no such take');
  writeJson(rejectedFile(root, slug), { ...loadRejected(root, slug), [String(take)]: { note, rejectedAt: new Date().toISOString() } });
  const { [slug]: was, ...rest } = loadApproved(root);
  if (was?.take === take) writeJson(join(reviewDir(root), 'approved.json'), rest);
}
