import type { ReactNode } from 'react';
import { isApiError, type CallSummary, type Scenario } from '@/api';
import { useMe } from '@/auth';
import { Button, EmptyState, ErrorState, ForbiddenState, Panel, Pill, SkeletonRows, Table, Timer, isVerifiedTier, type Column } from '@/ui';
import { useRecentCalls } from '../queries';

type Row = CallSummary & { readonly startedMs: number };

const columns: readonly Column<Row>[] = [
  { id: 'id', header: 'Call', cell: (call) => <span className="mono">{call.id}</span>, sortValue: (call) => call.id },
  { id: 'line', header: 'Line', cell: (call) => call.line ?? '-', sortValue: (call) => call.line ?? '' },
  { id: 'flow', header: 'Flow', cell: (call) => (call.flow === null || call.version === null ? '-' : <span className="mono">{`${call.flow}@${call.version}`}</span>) },
  { id: 'step', header: 'Step', cell: (call) => call.step ?? '-' },
  { id: 'tier', header: 'Tier', cell: (call) => <Pill tone={isVerifiedTier(call.tier) ? 'verified' : 'unverified'}>{call.tier ?? 'Unknown'}</Pill> },
  { id: 'time', header: 'Time', align: 'end', cell: (call) => (Number.isNaN(call.startedMs) ? '-' : <Timer since={call.startedMs} />), sortValue: (call) => call.startedMs },
];

interface RecentCallsPanelProps {
  /** Label in the header: which state this panel is showing. */
  readonly stateLabel: string;
  /** Fixture mode only: ask the fake server for a state. Leave out for the real answer. */
  readonly scenario?: Scenario;
}

/**
 * One panel, driven by one query. `PanelBody` is the pattern every screen copies:
 * loading, then forbidden, error, empty or data. Data the user already has is never hidden by an error.
 */
export function RecentCallsPanel({ stateLabel, scenario }: RecentCallsPanelProps) {
  const query = useRecentCalls(scenario);
  const hasRows = query.data !== undefined && query.data.items.length > 0;
  return (
    <Panel
      title="Recent calls"
      body={hasRows ? 'flat' : 'padded'}
      actions={
        <Pill tone="unverified" icon="layers">
          {stateLabel}
        </Pill>
      }
    >
      <PanelBody query={query} />
    </Panel>
  );
}

function PanelBody({ query }: { readonly query: ReturnType<typeof useRecentCalls> }): ReactNode {
  const me = useMe();
  const refetch = () => {
    void query.refetch();
  };

  if (query.data) {
    const { items } = query.data;
    if (items.length === 0) {
      return (
        <EmptyState
          title="No calls in the last hour"
          action={
            <Button size="sm" onClick={refetch}>
              Check again
            </Button>
          }
        >
          Calls appear here as they start.
        </EmptyState>
      );
    }
    const rows = items.map((call) => ({ ...call, startedMs: Date.parse(call.startedAt ?? '') }));
    return <Table label="Recent calls" columns={columns} rows={rows} getRowId={(call) => call.id} />;
  }

  if (query.isError) {
    if (isApiError(query.error) && query.error.forbidden) {
      return (
        <ForbiddenState>
          Recent calls need the supervisor role. Your {me.roles.length > 1 ? 'roles are' : 'role is'} {me.roles.join(', ')}. Ask a supervisor if you need access.
        </ForbiddenState>
      );
    }
    return (
      <ErrorState
        title="Could not load recent calls."
        onRetry={refetch}
        reference={isApiError(query.error) ? query.error.ref : undefined}
      >
        The console API did not answer. Your data is unchanged.
      </ErrorState>
    );
  }

  return <SkeletonRows label="Loading recent calls" />;
}
