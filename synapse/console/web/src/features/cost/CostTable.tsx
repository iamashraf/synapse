import { formatUsd, Table, type Column } from '@/ui';
import type { RoleCost } from './queries';

const n = new Intl.NumberFormat('en');

/** USD from the price table. A role with no price says "unpriced": null is never shown as zero. */
export function usd(value: number | null): string {
  if (value === null) return 'unpriced';
  return value < 0.01 && value > 0 ? `$${value.toFixed(5)}` : formatUsd(value);
}

/** Share of input tokens served from the cache; n/a for a role that wrote or read none. */
const hitRate = (r: RoleCost) => (r.cacheRead + r.cacheCreation === 0 ? 'n/a' : String(Math.round(r.hitRate * 100)));

export function CostTable({ label, roles, showCalls, showHitRate }: { readonly label: string; readonly roles: readonly RoleCost[]; readonly showCalls?: boolean; readonly showHitRate?: boolean }) {
  const columns: Column<RoleCost>[] = [
    { id: 'role', header: 'Role', nowrap: true, cell: (r) => <span className="mono">{r.role}</span> },
    ...(showCalls ? [{ id: 'calls', header: 'Calls', align: 'end' as const, cell: (r: RoleCost) => n.format(r.calls) }] : []),
    { id: 'requests', header: 'Requests', align: 'end', cell: (r) => n.format(r.requests) },
    { id: 'input', header: 'Input tokens', align: 'end', cell: (r) => n.format(r.input + r.cacheRead + r.cacheCreation) },
    { id: 'output', header: 'Output tokens', align: 'end', cell: (r) => n.format(r.output) },
    ...(showHitRate ? [{ id: 'hit', header: 'Cache hit %', align: 'end' as const, cell: (r: RoleCost) => hitRate(r) }] : []),
    { id: 'cost', header: 'Cost (USD)', align: 'end', cell: (r) => <span data-testid="cost-usd" data-priced={String(r.priced)}>{usd(r.costUsd)}</span> },
  ];
  return <Table label={label} columns={columns} rows={roles} getRowId={(r) => r.role} />;
}
