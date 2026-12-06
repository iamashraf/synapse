import { describe, expect, it } from 'vitest';
import { endpoints, type Parser } from '@/api';
import { parseAlerts } from '@/features/alerts/queries';
import { toolsEndpoints } from '@/features/tools/queries';
import { studioEndpoints } from '@/features/workflows/queries';

/** Each list of independent rows: one unreadable row is dropped and counted, the rest are kept. */
const cases: [string, Parser<{ readonly dropped: number }>, string, unknown, object][] = [
  ['tools', toolsEndpoints.tools.parse, 'items', { name: 't', title: 'T', connector: null, state: 'draft', builtin: false, kind: null, side_effect: null, breaker: null }, {}],
  ['connectors', toolsEndpoints.connectors.parse, 'items', { id: 'c', host: 'h', port: 443 }, {}],
  ['workflows', studioEndpoints.blocks.parse, 'items', { kind: 'flow', name: 'f', draft_rev: null, latest: null, test: null, live: null, gate: null }, { next: null }],
  ['flows', endpoints.flows.parse, 'items', { name: 'f', description: '', active: null, versions: [], can: [] }, { next: null }],
  ['lines', endpoints.lines.parse, 'items',
    { id: 'l', label: 'L', number: null, flow: 'f', version: 'v1', test_only: false, bound_at: null, by: null, can: [] }, { next: null }],
  ['shadowed lines', endpoints.shadowedLines.parse, 'items', { line: 'l', reason: 'number', reaches: 'main' }, {}],
  ['offers', endpoints.agentOffers.parse, 'offers',
    { eid: 'e', call_id: 'c', priority: 'high', trigger: 't', reason: 'r', offer_expires: 1, summary: 's', kind: 'voice' }, {}],
  ['alerts', parseAlerts, 'alerts',
    { id: 'a', kind: 'long_wait', call_id: null, caller_label: null, line: null, detail_code: null, raised_at: 'x', waited_seconds: null }, { truncated: null, server_time: 'x' }],
];

describe('list parsers drop and count an unreadable row', () => {
  it.each(cases)('%s', (_name, parse, key, good, rest) => {
    const parsed = parse({ ...rest, [key]: [good, { junk: true }, good] }) as { readonly dropped: number } & Record<string, unknown>;
    expect(parsed[key]).toHaveLength(2);
    expect(parsed.dropped).toBe(1);
  });
});
