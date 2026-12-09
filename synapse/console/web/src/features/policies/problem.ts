import { isApiError, type RetrievalBody } from '@/api';
import { messages } from './messages';

const p = messages.problem;

/** Our own sentence for a failed save: the server's text is never shown. */
export function saveProblem(error: unknown): string {
  if (!isApiError(error)) return p.other;
  if (error.code === 'sampling_unsupported') return p.sampling;
  if (error.code === 'embedding_unknown') return p.embedding;
  if (error.status === 422) return p.invalid;
  if (error.status === 403) return p.forbidden;
  if (error.status === 503) return p.unavailable;
  return p.other;
}

export interface Draft {
  readonly topK: string; readonly temperature: string; readonly topP: string;
  readonly method: RetrievalBody['method']; readonly minScore: string; readonly chunkTokens: string; readonly chunkOverlap: string; readonly embedding: string; readonly answerCache: boolean; readonly cacheSimilarity: string;
}

/** The wire body for a draft, or the first problem with it. Mirrors the server's bounds; the server still decides.
 *  Without `sampling` (the model refuses temperature and top-p) both go as null, so an old saved value is cleared. */
export function toBody(d: Draft, sampling: boolean): { readonly body: RetrievalBody } | { readonly problem: string } {
  const k = d.topK.trim() === '' ? NaN : Number(d.topK);
  const opt = (s: string) => (!sampling || s.trim() === '' ? null : Number(s));
  const t = opt(d.temperature);
  const tp = opt(d.topP);
  if (!Number.isInteger(k) || k < 1 || k > 6) return { problem: p.topK };
  if (t !== null && !(t >= 0 && t <= 1)) return { problem: p.temperature };
  if (tp !== null && !(tp > 0 && tp <= 1)) return { problem: p.topP };
  if (t !== null && tp !== null) return { problem: p.both };
  const min = d.minScore.trim() === '' ? null : Number(d.minScore);
  const sim = d.cacheSimilarity.trim() === '' ? NaN : Number(d.cacheSimilarity);
  if (min !== null && !(min >= 0 && min <= 1)) return { problem: p.minScore };
  if (!(sim >= 0.9 && sim <= 1)) return { problem: p.cacheSimilarity };
  const ct = d.chunkTokens.trim() === '' ? NaN : Number(d.chunkTokens);
  const co = d.chunkOverlap.trim() === '' ? NaN : Number(d.chunkOverlap);
  if (!Number.isInteger(ct) || ct < 64 || ct > 480) return { problem: p.chunkTokens };
  if (!Number.isInteger(co) || co < 0 || co > ct / 2) return { problem: p.chunkOverlap };
  return { body: { top_k: k, temperature: t, top_p: tp, method: d.method, min_score: min, chunk_tokens: ct, chunk_overlap: co, embedding: d.embedding, answer_cache: d.answerCache, cache_similarity: sim } };
}
