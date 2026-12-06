import { fixtureCostReport } from '@/api/fixtures/costReport';
import { routeLayer } from '@/api/fixtures/layer';

export const costLayer = routeLayer([
  { method: 'GET', path: /^\/api\/cost$/, make: (r) => fixtureCostReport(Number(/days=(\d+)/.exec(r.url)?.[1] ?? 7)) },
]);
