import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { addFixtureLayer, ApiError, arrayOf, literal, nullable, num, object, request, ShapeError, speaker, str, type Endpoint, type Parser } from '@/api';
import { itemKeys, type ItemKey } from './messages';

export type Result = 'yes' | 'partly' | 'no';
export type ListState = 'unreviewed' | 'reviewed' | 'all';
const result = literal('yes', 'partly', 'no');
const itemKey = literal(...itemKeys);
const POLL_MS = 30_000;

const row = object({
  call_id: str, caller_label: str, line: str, ended_at: str,
  verdict: literal('ok', 'flagged'), flags: arrayOf(itemKey),
  review_state: literal('unreviewed', 'reviewed'), reviewed_by: nullable(str),
});
export type ReviewRow = ReturnType<typeof row>;

const arrayOfUnknown: Parser<unknown[]> = (value, path = '$') => {
  if (!Array.isArray(value)) throw new ShapeError(path, 'array');
  return value as unknown[];
};
/** A bad row is dropped, not the whole list (design 7). */
const parseList: Parser<ReviewRow[]> = (value, path) =>
  object({ reviews: arrayOfUnknown })(value, path).reviews.flatMap((entry) => {
    try { return [row(entry)]; } catch { return []; }
  });

/** Exactly the five items, each once. */
const scorecard: Parser<{ item: ItemKey; score: Result | null; comment: string }[]> = (value, path = '$') => {
  const cards = arrayOf(object({ item: itemKey, score: nullable(result), comment: str }))(value, path);
  if (itemKeys.some((key) => cards.filter((c) => c.item === key).length !== 1) || cards.length !== itemKeys.length) throw new ShapeError(path, 'five scorecard items');
  return cards;
};
const numRecord: Parser<Record<string, number>> = (value, path = '$') => {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) throw new ShapeError(path, 'object');
  return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, num(v, `${path}.${k}`)]));
};
const saved = { scorecard, scored_by: nullable(str), scored_at: nullable(str), version: num };

const parseReview = object({
  call_id: str, caller_label: str, line: str, started_at: str, ended_at: str,
  transcript: arrayOf(object({ at: num, who: speaker, text: str })),
  timings: numRecord,
  signals: arrayOf(object({ code: str, at: num })),
  actions: arrayOf(object({ tool: str, at: num, outcome: str })),
  quality_verdict: nullable(object({ items: arrayOf(object({ item: itemKey, result, note: str })), summary: str })),
  trace_url: nullable(str),
  ...saved,
  can_score: (value, path = '$') => (typeof value === 'boolean' ? value : (() => { throw new ShapeError(path, 'boolean'); })()),
  can_score_reason: (value) => (value === 'own_call' || value === 'role' ? value : null),
});
export type Review = ReturnType<typeof parseReview>;
const parseSaved = object(saved);
export type Saved = ReturnType<typeof parseSaved>;

export interface ScoreBody {
  readonly expectedVersion: number;
  readonly scores: readonly { readonly item: ItemKey; readonly score: Result; readonly comment: string }[];
}

const listEndpoint = (state: ListState): Endpoint<'/api/reviews', never, ReviewRow[]> => ({ key: 'qualityList', method: 'GET', path: '/api/reviews', parse: parseList, search: `state=${state}` });
const reviewEndpoint: Endpoint<'/api/reviews/{cid}', never, Review> = { key: 'qualityReview', method: 'GET', path: '/api/reviews/{cid}', parse: parseReview };
const scoreEndpoint: Endpoint<'/api/reviews/{cid}/score', ScoreBody, Saved> = { key: 'qualityScore', method: 'PUT', path: '/api/reviews/{cid}/score', parse: parseSaved };

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).qualityLayer(r));

export function useReviewList(state: ListState) {
  return useQuery({
    queryKey: ['quality', 'list', state],
    refetchInterval: POLL_MS,
    queryFn: ({ signal }) =>
      // NOT WIRED YET: gateway route missing (GET /api/reviews)
      request(listEndpoint(state), { signal }),
  });
}

export const reviewKey = (cid: string) => ['quality', 'review', cid] as const;
const fetchReview = (cid: string, signal?: AbortSignal) =>
  // NOT WIRED YET: gateway route missing (GET /api/reviews/{cid})
  request(reviewEndpoint, { params: { cid }, ...(signal ? { signal } : {}) });

export function useReview(cid: string) {
  return useQuery({ queryKey: reviewKey(cid), queryFn: ({ signal }) => fetchReview(cid, signal) });
}

/** Confirmed, not optimistic: nothing changes on screen until the server answers. */
export function useScore(cid: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: ScoreBody): Promise<Saved> =>
      // NOT WIRED YET: gateway route missing (PUT /api/reviews/{cid}/score)
      request(scoreEndpoint, { params: { cid }, body }),
    onSuccess: (done) => {
      client.setQueryData<Review>(reviewKey(cid), (old) => (old ? { ...old, ...done } : old));
      void client.invalidateQueries({ queryKey: ['quality', 'list'] });
    },
    // A 409 body's current copy is read by asking again: the same code works for the real client, which drops extra body fields.
    onError: (error) => { if (error instanceof ApiError && error.status === 409) void client.invalidateQueries({ queryKey: reviewKey(cid) }); },
  });
}
