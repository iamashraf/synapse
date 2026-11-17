import { useQuery } from '@tanstack/react-query';
import { addFixtureLayer, arrayOf, literal, nullable, num, object, request, str, type Endpoint } from '@/api';
import { checkKeys } from './messages';

export type ListFilter = 'review' | 'all';
const check = literal('pass', 'fail', 'not_run');
const review = nullable(object({ verdict: literal('correct', 'incorrect'), reviewed_at: nullable(str) }));
const item = {
  answer_id: str, call_id: str, created_at: nullable(str), agent: nullable(str), question: str, status: str,
  gate_score: nullable(num), cited: arrayOf(str), tags: arrayOf(str), review,
};
const parseList = object({ answers: arrayOf(object(item)) });
const parseDetail = object({
  ...item,
  trace_id: nullable(str), spoken: str, failures: arrayOf(str),
  checks: object(Object.fromEntries(checkKeys.map((k) => [k, check])) as Record<(typeof checkKeys)[number], typeof check>),
  passages: arrayOf(object({ passage_id: str, n: num, document: str, tags: nullable(arrayOf(str)) })),
});
export type AnswerRow = ReturnType<typeof parseList>['answers'][number];
export type AnswerDetail = ReturnType<typeof parseDetail>;

const listEndpoint = (filter: ListFilter): Endpoint<'/api/answers', never, ReturnType<typeof parseList>> =>
  ({ key: 'answersList', method: 'GET', path: '/api/answers', parse: parseList, search: filter === 'review' ? 'unreviewed=true&limit=50' : 'limit=50' });
const detailEndpoint: Endpoint<'/api/answers/{answer_id}', never, AnswerDetail> = { key: 'answerDetail', method: 'GET', path: '/api/answers/{answer_id}', parse: parseDetail };

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).answersLayer(r));

export function useAnswerList(filter: ListFilter) {
  return useQuery({ queryKey: ['answers', 'list', filter], queryFn: ({ signal }) => request(listEndpoint(filter), { signal }).then((r) => r.answers) });
}

export function useAnswer(aid: string) {
  return useQuery({ queryKey: ['answers', 'detail', aid], queryFn: ({ signal }) => request(detailEndpoint, { params: { answer_id: aid }, signal }) });
}
