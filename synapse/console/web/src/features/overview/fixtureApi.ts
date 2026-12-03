import { fixtureCostReport } from '@/api/fixtures/costReport';
import { routeLayer } from '@/api/fixtures/layer';

const at = (m: number) => new Date(Date.UTC(2026, 10, 13, 14, 2, 11) - m * 60_000).toISOString();

/** Wire-shaped answers for the three routes the shared fixture transport does not serve. */
export const overviewLayer = routeLayer([
  { method: 'GET', path: /^\/api\/cost$/, make: () => ({ ...fixtureCostReport(7), total_usd: 4.3721 }) },
  { method: 'GET', path: /^\/api\/reviews$/, make: () => ({ reviews: [{ review_state: 'unreviewed' }, { review_state: 'unreviewed' }, { review_state: 'unreviewed' }] }) },
  {
    method: 'GET', path: /^\/api\/audit$/,
    make: () => ({
      items: [
        { ts: at(2), actor: 'ari', action: 'flows.publish', outcome: 'success' },
        { ts: at(9), actor: 'ari', action: 'lines.bind', outcome: 'success' },
        { ts: at(31), actor: 'noor', action: 'users.reset', outcome: 'success' },
        { ts: at(44), actor: 'ari', action: 'tools.transition', outcome: 'refused' },
        { ts: at(80), actor: 'noor', action: 'retrieval.write', outcome: 'success' },
      ],
      total: 214, chain: 'ok',
    }),
  },
]);
