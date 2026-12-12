import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { addFixtureLayer, apiQuery, bool, DISPOSITIONS, droppedOf, field, literal, nullable, num, object, rowsOf, str, type Endpoint } from '@/api';

export const PAGE = 20; // the server's page size; it caps it too
const row = object({
  call: str, channel: literal('voice', 'chat'), line: nullable(str), at: nullable(str), seconds: nullable(num), state: literal('live', 'ended'),
  disposition: nullable(literal(...DISPOSITIONS)), taken_over: bool, not_connected: bool, summary: bool, transferred_to: nullable(str),
});
export type HandledCall = ReturnType<typeof row>;
const page = object({ items: rowsOf(row), dropped: field('items', droppedOf(row)), total: num, offset: num, limit: num });

const list = (offset: number): Endpoint<'/api/agent/calls', never, ReturnType<typeof page>> => ({
  key: `myCalls-${String(offset)}`, method: 'GET', path: '/api/agent/calls', parse: page, search: `offset=${String(offset)}`,
});

if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./myCallsFixture')).myCallsLayer(r));

export const useMyCalls = (offset: number) => useQuery({ ...apiQuery(list(offset)), placeholderData: keepPreviousData });
