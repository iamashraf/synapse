import type { ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { apiQuery, isApiError, studioBlocks, type StudioSummary } from '@/api';
import { useCan } from '@/auth';
import { DroppedNote, EmptyState, ErrorState, Link, Panel, Pill, SkeletonRows, Table, formatVersion, href, type Column } from '@/ui';
import { messages } from './messages';

const m = messages.studio;

/** Flows built in the studio (assistant or Workflows), read from the studio: never copied into flows/. Each opens in Workflows, where its gate is. */
export function StudioFlows() {
  return useCan()('studio.read') ? <Section /> : null;
}

function Section() {
  const query = useQuery(apiQuery(studioBlocks));
  const columns: readonly Column<StudioSummary>[] = [
    { id: 'name', header: m.columns.name, sortValue: (o) => o.name, cell: (o) => <Link to={href('/workflows/:kind/:name', { kind: o.kind, name: o.name })} className="mono" aria-label={m.open(o.name)}>{o.name}</Link> },
    { id: 'test', header: m.columns.test, cell: (o) => (o.test === null ? <span className="muted">{m.noTest}</span> : <Pill tone="unverified" icon="flow">{m.envTest(formatVersion(o.test.version))}</Pill>) },
    { id: 'live', header: m.columns.live, cell: (o) => (o.live === null ? <span className="muted">{m.noLive}</span> : <Pill tone={o.live.disabled ? 'warning' : 'verified'}>{(o.live.disabled ? m.disabled : m.envLive)(formatVersion(o.live.version))}</Pill>) },
  ];
  let body: ReactNode;
  if (query.data) {
    const rows = query.data.items.filter((o) => o.kind === 'flow');
    body = rows.length > 0 ? <Table label={m.title} columns={columns} rows={rows} getRowId={(o) => o.name} /> : query.data.dropped === 0 && <EmptyState title={m.empty}>{m.where}</EmptyState>;
  } else if (query.isError) {
    body = <ErrorState title={m.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(query.error) ? query.error.ref : undefined}>{m.error.body}</ErrorState>;
  } else body = <SkeletonRows label={m.loading} />;
  return (
    <section aria-label={m.title}>
      <Panel title={m.title} headingLevel={2} body="flat" {...(query.data?.next == null ? {} : { footer: <span className="sm muted">{m.more}</span> })}>
        <p className="sm muted flows-studio-intro">{m.intro}</p>
        {body}
        <DroppedNote count={query.data?.dropped} />
      </Panel>
    </section>
  );
}
