import { fixtureCostReport } from '@/api/fixtures/costReport';
import { routeLayer } from '@/api/fixtures/layer';

/** GET /api/cost for the console in fixture mode; `days` picks how many days of the split show. */
export const costLayer = routeLayer([
  { method: 'GET', path: /^\/api\/cost$/, make: (r) => fixtureCostReport(Number(/days=(\d+)/.exec(r.url)?.[1] ?? 7)) },
]);
