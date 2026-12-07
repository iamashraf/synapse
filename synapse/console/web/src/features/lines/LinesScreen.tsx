import { useState, type ReactNode } from 'react';
import { isApiError, type Line, type Role, type Scenario } from '@/api';
import { Can, roleName, rolesFor, useMe } from '@/auth';
import { isLiveStale, useLiveState } from '@/live';
import { Button, DroppedNote, EmptyState, ErrorState, ForbiddenNotice, PageHeader, Panel, PanelErrorBoundary, Pill, SkeletonRows, Table, UntrustedText, formatDateTime, formatVersion, type Column } from '@/ui';
import { BindDialog } from './BindDialog';
import { messages } from './messages';
import { ShadowedLines } from './ShadowedLines';
import { StudioLines } from './StudioLines';
import { useFlowVersions, useLines } from './queries';
import './LinesScreen.css';

/** `scenario` is for tests and the fixture demo only; the route renders it with none. */
export default function LinesScreen({ scenario }: { readonly scenario?: Scenario }) {
  return (
    <>
      <PageHeader title={messages.title}>{messages.intro}</PageHeader>
      <PanelErrorBoundary what="phone numbers">
        <LinesPanel {...(scenario === undefined ? {} : { scenario })} />
      </PanelErrorBoundary>
      <PanelErrorBoundary what="the studio lines">
        <StudioLines />
      </PanelErrorBoundary>
      <PanelErrorBoundary what="the shadowed studio lines">
        <ShadowedLines />
      </PanelErrorBoundary>
    </>
  );
}

function LinesPanel({ scenario }: { readonly scenario?: Scenario }) {
  const query = useLines(scenario);
  const flows = useFlowVersions();
  const me = useMe();
  const stale = isLiveStale(useLiveState().status);
  // `n` remounts the dialog for each opening, so its choices start fresh; the dialog stays mounted when closed so focus returns to its button.
  const [dialog, setDialog] = useState<{ readonly id: string; readonly open: boolean; readonly n: number } | null>(null);
  const refetch = () => { void query.refetch(); };

  if (query.data) {
    const lines = query.data.items;
    if (lines.length === 0) {
      return (
        <EmptyState title={messages.empty.title} action={<Button size="sm" onClick={refetch}>{messages.empty.again}</Button>}>
          {messages.empty.body}
        </EmptyState>
      );
    }
    const columns: readonly Column<Line>[] = [
      {
        id: 'number',
        header: messages.columns.number,
        cell: (line) => (
          <>
            <b><UntrustedText text={line.label} /></b>{' '}
            <span className="mono">{line.number ?? messages.noNumber}</span>
          </>
        ),
        sortValue: (line) => line.label,
      },
      { id: 'runs', header: messages.columns.runs, cell: (line) => <span className="mono lines-runs">{messages.runs(line.flow, formatVersion(line.version))}</span> },
      { id: 'takes', header: messages.columns.takes, cell: (line) => <Pill tone={line.testOnly ? 'warning' : 'verified'}>{line.testOnly ? messages.takes.test : messages.takes.callers}</Pill> },
      { id: 'changed', header: messages.columns.changed, cell: (line) => (line.boundAt === null ? messages.notRecorded : formatDateTime(line.boundAt)) },
      { id: 'by', header: messages.columns.by, cell: (line) => (line.by === null ? '' : <span className="lines-nowrap"><UntrustedText text={line.by} /></span>) },
      {
        id: 'actions',
        header: '',
        cell: (line) => (
          <Can action="lines.bind" resource={line}>
            <Button size="sm" aria-label={messages.changeLabel(line.label)} {...(flows.data === undefined ? { disabledReason: flows.isError ? messages.versionsUnavailable : messages.loadingVersions } : {})} onClick={() => { setDialog((d) => ({ id: line.id, open: true, n: (d?.n ?? 0) + 1 })); }}>
              {messages.change}
            </Button>
          </Can>
        ),
      },
    ];
    const chosen = dialog && lines.find((l) => l.id === dialog.id);
    return (
      <>
        {flows.isError && (
          <ErrorState title={messages.versionsError.title} onRetry={() => { void flows.refetch(); }}>{messages.versionsError.body}</ErrorState>
        )}
        <Panel title={messages.title} body="flat">
          <Table label={messages.tableLabel} columns={columns} rows={lines} getRowId={(line) => line.id} stale={stale} />
          <DroppedNote count={query.data.dropped} />
        </Panel>
        {dialog && chosen && flows.data && (
          <BindDialog key={dialog.n} open={dialog.open} line={chosen} flows={flows.data.items} onClose={() => { setDialog((d) => d && { ...d, open: false }); }} />
        )}
      </>
    );
  }

  if (query.isError) return failure(query.error, me.roles, refetch);
  return <SkeletonRows label={messages.loading} />;
}

function failure(error: unknown, role: readonly Role[], retry: () => void): ReactNode {
  if (isApiError(error) && error.forbidden) return <ForbiddenNotice what={messages.forbiddenWhat} needed={rolesFor('lines.read')} yours={roleName(role)} />;
  return (
    <ErrorState title={messages.error.title} onRetry={retry} reference={isApiError(error) ? error.ref : undefined}>
      {messages.error.body}
    </ErrorState>
  );
}
