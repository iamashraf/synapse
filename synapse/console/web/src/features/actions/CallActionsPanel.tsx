import { isApiError } from '@/api';
import { ErrorState, ForbiddenState, Panel, Pill, SkeletonRows, Table, formatClock, type Column } from '@/ui';
import { actionMessages as m } from './messages';
import { useCallActions, type ActionItem } from './queries';

const columns: Column<ActionItem>[] = [
  { id: 'time', header: m.columns.time, cell: (a) => <span className="mono">{a.at === null ? '' : formatClock(a.at)}</span> },
  { id: 'action', header: m.columns.action, cell: (a) => m.labels[a.action] },
  {
    id: 'outcome', header: m.columns.outcome,
    cell: (a) => (a.outcome === 'done' ? <Pill tone="verified" icon="check">{m.outcomes.done}</Pill> : <Pill tone="warning">{m.outcomes.refused}</Pill>),
  },
];

/** What call-state recorded for the call's card acts: time, label, outcome. Never ids, reasons or agents. Shown with calls.watch. */
export function CallActionsPanel({ callId, live = false }: { readonly callId: string; readonly live?: boolean }) {
  const q = useCallActions(callId, live);
  const e = q.error;
  const rowIndex = new Map(q.data?.items.map((a, i) => [a, i]));
  return (
    <Panel title={m.title} footer={<span className="xs muted">{m.footer}{q.data?.truncated === true && ` ${m.truncated}`}</span>}>
      <div data-testid="call-actions">
        {q.data ? (
          q.data.items.length === 0 ? (
            <p className="sm muted" data-testid="call-actions-empty">{m.empty}</p>
          ) : (
            <Table
              label={m.title}
              columns={columns}
              rows={q.data.items}
              getRowId={(a) => `${String(rowIndex.get(a))}-${a.at ?? ''}-${a.action}-${a.outcome}`}
              rowAttrs={(a) => ({ 'data-testid': 'call-actions-row', 'data-action': a.action, 'data-outcome': a.outcome })}
            />
          )
        ) : q.isError ? (
          isApiError(e) && e.forbidden ? (
            <ForbiddenState>{m.forbidden}</ForbiddenState>
          ) : (
            <div data-testid="call-actions-error">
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
