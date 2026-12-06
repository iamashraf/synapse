import { isApiError } from '@/api';
import { messages } from './messages';

const p = messages.problem;

/** Our own sentence for a failed save: the server's text is never shown. */
export function saveProblem(error: unknown): string {
  if (!isApiError(error)) return p.other;
  if (error.code === 'citation_mandatory') return p.citation;
  if (error.code === 'sampling_unsupported') return p.sampling;
  if (error.status === 422) return p.invalid;
  if (error.status === 403) return p.forbidden;
  if (error.status === 503) return p.unavailable;
  return p.other;
}

export interface Draft { readonly topK: string; readonly temperature: string; readonly topP: string; readonly citation: boolean }

/** The wire body for a draft, or the first problem with it. Mirrors the server's bounds; the server still decides.
 *  Without `sampling` (the model refuses temperature and top-p) both go as null, so an old saved value is cleared. */
export function toBody(d: Draft, sampling: boolean): { readonly body: { top_k: number; temperature: number | null; top_p: number | null; citation_required: boolean } } | { readonly problem: string } {
  const k = d.topK.trim() === '' ? NaN : Number(d.topK);
  const opt = (s: string) => (!sampling || s.trim() === '' ? null : Number(s));
  const t = opt(d.temperature);
  const tp = opt(d.topP);
  if (!Number.isInteger(k) || k < 1 || k > 6) return { problem: p.topK };
  if (t !== null && !(t >= 0 && t <= 1)) return { problem: p.temperature };
  if (tp !== null && !(tp > 0 && tp <= 1)) return { problem: p.topP };
  if (t !== null && tp !== null) return { problem: p.both };
  return { body: { top_k: k, temperature: t, top_p: tp, citation_required: d.citation } };
}
