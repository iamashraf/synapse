import { useState, type ReactNode } from 'react';
import { isApiError, useBlocks, type StudioSummary } from '@/api';
import { useCan } from '@/auth';
import { Button, DroppedNote, EmptyState, ErrorState, Link, Panel, Pill, SkeletonRows, Table, formatVersion, href, type Column } from '@/ui';
import { messages } from './messages';
import { StudioBindDialog } from './StudioBindDialog';

const m = messages.studioLines;

/** Studio lines live in the studio, not flows/: read from it, saved to it as drafts, released only through its gate. */
export function StudioLines() {
  return useCan()('studio.read') ? <Section /> : null;
}

function Section() {
  const can = useCan();
  const query = useBlocks('binding');
  const flows = useBlocks('flow'); // the bind dialog offers live flows
  // `n` remounts the dialog for each opening, so its choices start fresh; it stays mounted when closed so focus returns to its button.
  const [dialog, setDialog] = useState<{ readonly open: boolean; readonly n: number } | null>(null);
  const columns: readonly Column<StudioSummary>[] = [
    { id: 'name', header: m.columns.name, sortValue: (o) => o.name, cell: (o) => <Link to={href('/workflows/:kind/:name', { kind: o.kind, name: o.name })} className="mono" aria-label={m.open(o.name)}>{o.name}</Link> },
    { id: 'test', header: m.columns.test, cell: (o) => (o.test === null ? <span className="muted">{m.noTest}</span> : <Pill tone="unverified" icon="flow">{m.envTest(formatVersion(o.test.version))}</Pill>) },
    { id: 'live', header: m.columns.live, cell: (o) => (o.live === null ? <span className="muted">{m.noLive}</span> : <Pill tone={o.live.disabled ? 'warning' : 'verified'}>{(o.live.disabled ? m.disabled : m.envLive)(formatVersion(o.live.version))}</Pill>) },
  ];
  let body: ReactNode;
  if (query.data) {
    const rows = query.data.items.filter((o) => o.kind === 'binding');
    body = rows.length > 0 ? <Table label={m.title} columns={columns} rows={rows} getRowId={(o) => o.name} /> : query.data.dropped === 0 && <EmptyState title={m.empty}>{m.where}</EmptyState>;
  } else if (query.isError) {
    body = <ErrorState title={m.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(query.error) ? query.error.ref : undefined}>{m.error.body}</ErrorState>;
  } else body = <SkeletonRows label={m.loading} />;
  const add = query.data && can('studio.build') && (
    <Button size="sm" icon="flow" onClick={() => { setDialog((d) => ({ open: true, n: (d?.n ?? 0) + 1 })); }}>{m.add}</Button>
  );
  return (
    <section aria-label={m.title}>
      <Panel title={m.title} headingLevel={2} body="flat" {...(add ? { actions: add } : {})} {...(query.data?.next == null ? {} : { footer: <span className="sm muted">{m.more}</span> })}>
        <p className="sm muted lines-studio-intro">{m.intro}</p>
        {body}
        <DroppedNote count={query.data?.dropped} />
      </Panel>
      {dialog && query.data && <StudioBindDialog key={dialog.n} open={dialog.open} objects={[...(flows.data?.items ?? []), ...query.data.items]} onClose={() => { setDialog((d) => d && { ...d, open: false }); }} />}
    </section>
  );
}
