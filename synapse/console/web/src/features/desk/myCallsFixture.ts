import { ApiError } from '@/api';
import { routeLayer } from '@/api/fixtures/layer';
import type { HandledCall } from './myCalls';

export type MyCallsScenario = 'ok' | 'empty' | 'error' | 'many' | 'unreadable';

const ROWS: HandledCall[] = [
  { call: '7c21', channel: 'chat', line: 'lost_card_line', at: '2026-11-13T13:55:02Z', seconds: null, state: 'live', disposition: null, taken_over: false, not_connected: false, summary: true, transferred_to: null },
  { call: 'a9e4', channel: 'voice', line: 'lost_card_line', at: '2026-11-13T13:20:41Z', seconds: 312, state: 'ended', disposition: 'resolved', taken_over: false, not_connected: false, summary: true, transferred_to: null },
  { call: '03bd', channel: 'voice', line: 'help_line', at: '2026-11-13T12:47:10Z', seconds: 95, state: 'ended', disposition: 'transferred', taken_over: false, not_connected: false, summary: true, transferred_to: 'Specialists' },
  { call: '5f18', channel: 'chat', line: null, at: '2026-11-13T11:02:33Z', seconds: null, state: 'ended', disposition: null, taken_over: true, not_connected: false, summary: false, transferred_to: null },
  { call: 'e660', channel: 'voice', line: 'help_line', at: '2026-11-12T16:40:05Z', seconds: 41, state: 'ended', disposition: 'no_answer', taken_over: false, not_connected: false, summary: false, transferred_to: null },
  { call: '2b7a', channel: 'chat', line: 'lost_card_line', at: '2026-11-12T15:12:59Z', seconds: 1260, state: 'ended', disposition: 'callback_needed', taken_over: false, not_connected: false, summary: true, transferred_to: null },
  { call: '91c0', channel: 'voice', line: 'help_line', at: '2026-11-12T10:05:44Z', seconds: 188, state: 'ended', disposition: null, taken_over: false, not_connected: false, summary: false, transferred_to: null },
  { call: 'd4f2', channel: 'voice', line: 'help_line', at: '2026-11-12T09:31:20Z', seconds: null, state: 'ended', disposition: null, taken_over: false, not_connected: true, summary: true, transferred_to: null },
];

/** Tests choose the state here; `seen` lists each offset asked for. */
export const myCallsControl: { scenario: MyCallsScenario; seen: number[] } = { scenario: 'ok', seen: [] };
export function resetMyCallsFixture(): void { Object.assign(myCallsControl, { scenario: 'ok', seen: [] }); }

const many = Array.from({ length: 23 }, (_, i) => ({ ...ROWS[1], call: (0xa000 + i).toString(16) }) as HandledCall);

export const myCallsLayer = routeLayer([{ method: 'GET', path: /^\/api\/agent\/calls$/, make: (r) => {
  const offset = Number(new URL(r.url, 'http://x').searchParams.get('offset') ?? 0);
  myCallsControl.seen.push(offset);
  if (myCallsControl.scenario === 'error') throw new ApiError('http', 'fixture 503', 503, 'dependency_down', 'e-fixture');
  const all = myCallsControl.scenario === 'empty' ? [] : myCallsControl.scenario === 'many' ? many
    : myCallsControl.scenario === 'unreadable' ? [...ROWS, { ...ROWS[1], call: 'bad1', channel: 'fax' } as unknown as HandledCall] : ROWS;
  return { items: all.slice(offset, offset + 20), total: all.length, offset, limit: 20 };
} }]);
