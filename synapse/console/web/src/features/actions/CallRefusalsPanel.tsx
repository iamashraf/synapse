import { isApiError } from '@/api';
import { ErrorState, ForbiddenState, Panel, Pill, SkeletonRows, Table, formatClock, type Column } from '@/ui';
import { refusalMessages as m } from './messages';
import { useCallRefusals, type RefusalItem } from './queries';

const columns: Column<RefusalItem>[] = [
  { id: 'time', header: m.columns.time, cell: (a) => <span className="mono">{a.at === null ? m.unknownTime : formatClock(a.at)}</span> },
  { id: 'action', header: m.columns.action, cell: (a) => m.labels[a.action] },
  { id: 'outcome', header: m.columns.outcome, cell: () => <Pill tone="warning">{m.refused}</Pill> },
];

/** Verification attempts call-state refused: time, label, outcome. Never what was typed, ids or reasons. Shown with calls.watch. */
export function CallRefusalsPanel({ callId, live = false }: { readonly callId: string; readonly live?: boolean }) {
  const q = useCallRefusals(callId, live);
  const e = q.error;
  const rowIndex = new Map(q.data?.items.map((a, i) => [a, i]));
  return (
    <Panel title={m.title} footer={<span className="xs muted">{m.footer}</span>}>
      <div data-testid="call-refusals">
        {q.data ? (
          q.data.items.length === 0 ? (
            <p className="sm muted" data-testid="call-refusals-empty">{m.empty}</p>
          ) : (
            <Table
              label={m.title}
              columns={columns}
              rows={q.data.items}
              getRowId={(a) => String(rowIndex.get(a))}
              rowAttrs={(a) => ({ 'data-testid': 'call-refusals-row', 'data-action': a.action })}
            />
          )
        ) : q.isError ? (
          isApiError(e) && e.forbidden ? (
            <ForbiddenState>{m.forbidden}</ForbiddenState>
          ) : (
            <div data-testid="call-refusals-error">
              <ErrorState title={m.errorTitle} onRetry={() => { void q.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>{m.errorBody}</ErrorState>
            </div>
          )
        ) : (
          <SkeletonRows label={m.loading} />
        )}
      </div>
    </Panel>
  );
}
