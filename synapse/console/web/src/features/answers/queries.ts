import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { addFixtureLayer, arrayOf, droppedOf, field, literal, nullable, num, object, optional, request, rowsOf, str, type Endpoint } from '@/api';
import { checkKeys } from './messages';

export type ListFilter = 'review' | 'all';
const check = literal('pass', 'fail', 'not_run');
const review = nullable(object({ verdict: literal('correct', 'incorrect'), reviewed_at: nullable(str) }));
const item = {
  answer_id: str, call_id: str, created_at: nullable(str), agent: nullable(str), question: str, status: str,
  gate_score: nullable(num), cited: arrayOf(str), tags: arrayOf(str), review,
};
const parseList = object({ answers: rowsOf(object(item)), dropped: field('answers', droppedOf(object(item))) });
const parseDetail = object({
  ...item,
  trace_id: nullable(str), spoken: str, failures: arrayOf(str), provider: nullable(str), route: nullable(str), route_why: nullable(str),
  checks: object(Object.fromEntries(checkKeys.map((k) => [k, check])) as Record<(typeof checkKeys)[number], typeof check>),
  passages: arrayOf(object({ passage_id: str, n: num, document: str, tags: nullable(arrayOf(str)), purged_at: optional(str) })),
});
export type AnswerRow = ReturnType<typeof parseList>['answers'][number];
export type AnswerDetail = ReturnType<typeof parseDetail>;

const listEndpoint = (filter: ListFilter): Endpoint<'/api/answers', never, ReturnType<typeof parseList>> =>
  ({ key: 'answersList', method: 'GET', path: '/api/answers', parse: parseList, search: filter === 'review' ? 'unreviewed=true&limit=50' : 'limit=50' });
const detailEndpoint: Endpoint<'/api/answers/{answer_id}', never, AnswerDetail> = { key: 'answerDetail', method: 'GET', path: '/api/answers/{answer_id}', parse: parseDetail };
const parseReviewed = object({ answer_id: str, review: object({ verdict: literal('correct', 'incorrect'), reviewed_at: nullable(str) }) });
export interface ReviewBody { readonly verdict: 'correct' | 'incorrect'; readonly note: string }
const reviewPost: Endpoint<'/api/answers/{answer_id}/review', ReviewBody, ReturnType<typeof parseReviewed>> =
  { key: 'answerReview', method: 'POST', path: '/api/answers/{answer_id}/review', parse: parseReviewed };

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).answersLayer(r));

export function useAnswerList(filter: ListFilter) {
  return useQuery({ queryKey: ['answers', 'list', filter], queryFn: ({ signal }) => request(listEndpoint(filter), { signal }) });
}

export function useAnswer(aid: string) {
  return useQuery({ queryKey: ['answers', 'detail', aid], queryFn: ({ signal }) => request(detailEndpoint, { params: { answer_id: aid }, signal }),
    // Each open writes an audit row: a window focus is not a read anyone chose.
    refetchOnWindowFocus: false });
}

/** Not optimistic. Refetched after any answer, even a failed one: an unknown outcome may have been saved. */
export function useReview(aid: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: ReviewBody) => request(reviewPost, { params: { answer_id: aid }, body }),
    onSettled: () => client.invalidateQueries({ queryKey: ['answers'] }),
  });
}
