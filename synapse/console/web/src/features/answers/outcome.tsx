import { Pill, UntrustedText } from '@/ui';
import { messages as m } from './messages';

export const isRefused = (status: string): boolean => status === 'refused_in_code' || status === 'not_in_context';

/** Grounded, refused, or the server's own status code for anything else. */
export function Outcome({ status }: { readonly status: string }) {
  if (status === 'cited') return <Pill tone="verified" icon="check">{m.outcome.grounded}</Pill>;
  if (isRefused(status)) return <Pill tone="warning" icon="flag">{m.outcome.refused}</Pill>;
  return <Pill tone="unverified"><UntrustedText text={status} /></Pill>;
}

export function ReviewPill({ review }: { readonly review: { readonly verdict: 'correct' | 'incorrect' } | null }) {
  if (review === null) return <Pill tone="unverified" icon="clock">{m.review.unreviewed}</Pill>;
  return review.verdict === 'correct' ? <Pill tone="human" icon="check">{m.review.correct}</Pill> : <Pill tone="danger" icon="flag">{m.review.incorrect}</Pill>;
}

export const score = (v: number | null): string => (v === null ? m.outcome.none : v.toFixed(2));

/** Whether the answer came from the answer cache; nothing for a turn that could not use it. */
export function CachePill({ cache }: { readonly cache: 'hit' | 'miss' | null }) {
  return cache === null ? null : <Pill tone={cache === 'hit' ? 'verified' : 'unverified'}>{m.cache[cache]}</Pill>;
}
