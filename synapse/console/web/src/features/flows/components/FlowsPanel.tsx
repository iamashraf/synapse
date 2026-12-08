import { useId, useState, type ReactNode } from 'react';
import { isApiError, type FlowSummary, type Role, type Scenario } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { isLiveStale, useLiveState } from '@/live';
import { Button, DroppedNote, EmptyState, ErrorState, ForbiddenNotice, Icon, Panel, PanelErrorBoundary, Pill, SkeletonRows, Table, UntrustedText, flowStateLabel, formatVersion, type Column } from '@/ui';
import { formatWhen, latestVersion, stateTone } from '../format';
import { messages } from '../messages';
import { useFlows } from '../queries';
import { VersionHistory } from './VersionHistory';

/** One panel, one query: loading, forbidden, error, empty or the table (the states/ pattern). */
export function FlowsPanel({ scenario }: { readonly scenario?: Scenario }) {
  const query = useFlows(scenario);
  const me = useMe();
  const stale = isLiveStale(useLiveState().status);
  const historyId = useId();
  const [open, setOpen] = useState<string | null>(null);
  const refetch = () => {
    void query.refetch();
  };

  if (query.data) {
    const flows = query.data.items;
    if (flows.length === 0) {
      return (
        <EmptyState title={messages.empty.title} action={<Button size="sm" onClick={refetch}>{messages.empty.again}</Button>}>
          {messages.empty.body}
        </EmptyState>
      );
    }
    const columns: readonly Column<FlowSummary>[] = [
      {
        id: 'name',
        header: messages.columns.name,
        cell: (flow) => (
          <button
            type="button"
            className="flows-toggle"
            aria-expanded={flow.name === open}
            aria-controls={flow.name === open ? historyId : undefined}
            aria-label={messages.expand(flow.name)}
            onClick={() => { setOpen(flow.name === open ? null : flow.name); }}
          >
            <Icon name={flow.name === open ? 'chevron-down' : 'chevron-right'} size="sm" />
            <span className="mono">{flow.name}</span>
          </button>
        ),
        sortValue: (flow) => flow.name,
      },
      { id: 'description', header: messages.columns.description, cell: (flow) => <span className="flows-clamp"><UntrustedText text={flow.description} /></span> },
      {
        id: 'active',
        header: messages.columns.active,
        cell: (flow) =>
          flow.active === null ? (
            <Pill tone="unverified">{messages.noActive}</Pill>
          ) : (
            <Pill tone="verified">{messages.active(formatVersion(flow.active))}</Pill>
          ),
      },
      { id: 'bound', header: messages.bound.column, cell: (flow) => (flow.bindings?.length ? messages.bound.count(flow.bindings.length) : messages.bound.none) },
      { id: 'versions', header: messages.columns.versions, align: 'end', cell: (flow) => flow.versions.length },
      {
        id: 'latest',
        header: messages.columns.latest,
        cell: (flow) => {
          const latest = latestVersion(flow);
          return latest ? <Pill tone={stateTone[latest.state]}>{flowStateLabel(latest.state)}</Pill> : null;
        },
      },
      { id: 'changed', header: messages.columns.changed, cell: (flow) => formatWhen(latestVersion(flow)?.createdAt ?? '') },
      { id: 'by', header: messages.columns.by, cell: (flow) => <span className="flows-nowrap"><UntrustedText text={latestVersion(flow)?.by ?? ''} /></span> },
    ];
    return (
      <div className="flows-stack">
        <PanelErrorBoundary what="the flows list">
          <Panel title={messages.listLabel} body="flat">
            <Table
              label={messages.tableLabel}
              columns={columns}
              rows={flows}
              getRowId={(flow) => flow.name}
              {...(open === null ? {} : { selectedId: open })}
              stale={stale}
              // The history opens under its own row, not under the table.
              detail={(flow) => (flow.name !== open ? undefined : (
                <PanelErrorBoundary what="the version history">
                  <VersionHistory flow={flow} id={historyId} />
                </PanelErrorBoundary>
              ))}
            />
            <DroppedNote count={query.data.dropped} />
          </Panel>
        </PanelErrorBoundary>
      </div>
    );
  }

  if (query.isError) return failure(query.error, me.role, refetch);
  return <SkeletonRows label={messages.loading} />;
}

function failure(error: unknown, role: Role, retry: () => void): ReactNode {
  if (isApiError(error) && error.forbidden) return <ForbiddenNotice what={messages.forbiddenWhat} needed={rolesFor('flows.read')} yours={roleName(role)} />;
  return (
    <ErrorState title={messages.error.title} onRetry={retry} reference={isApiError(error) ? error.ref : undefined}>
      {messages.error.body}
    </ErrorState>
  );
}
