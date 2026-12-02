import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { isApiError } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { EmptyState, ErrorState, ForbiddenNotice, Link, PageHeader, Pill, SkeletonRows, Table, formatVersion, href, type Column } from '@/ui';
import { allBlocksQuery } from './allBlocks';
import { messages as m } from './messages';
import './workspace.css';

type Flow = NonNullable<ReturnType<typeof useBlocks>['data']>[number];
const useBlocks = () => useQuery(allBlocksQuery);

const stateOf = (f: Flow) => f.draftRev !== null ? <Pill tone="unverified" icon="file">{m.picker.draft(f.draftRev)}</Pill>
  : f.latest?.state === 'candidate' ? <Pill tone="warning">{m.picker.candidate(formatVersion(f.latest.version))}</Pill>
  : <span className="muted">{m.picker.noDraft}</span>;

/** /builder/flows: the studio flows. A flow opens in the workspace; a new one starts in Builder chat. */
export default function FlowPickerScreen() {
  const query = useBlocks();
  const me = useMe();
  const [find, setFind] = useState('');
  let body;
  if (query.isError) {
    body = isApiError(query.error) && query.error.forbidden
      ? <ForbiddenNotice what={m.picker.title} needed={rolesFor('studio.read')} yours={roleName(me.roles)} />
      : <ErrorState title={m.picker.failed} reference={isApiError(query.error) ? query.error.ref : undefined} onRetry={() => { void query.refetch(); }} />;
  } else if (!query.data) {
    body = <SkeletonRows label={m.picker.loading} />;
  } else {
    const flows = query.data.filter((b) => b.kind === 'flow');
    const rows = flows.filter((f) => f.name.includes(find.trim().toLowerCase()));
    const columns: readonly Column<Flow>[] = [
      { id: 'name', header: m.picker.columns.flow, sortValue: (f) => f.name, cell: (f) => <Link to={href('/builder/flows/:name', { name: f.name })} className="mono" aria-label={m.picker.open(f.name)}>{f.name}</Link> },
      { id: 'state', header: m.picker.columns.state, cell: stateOf },
      { id: 'live', header: m.picker.columns.live, cell: (f) => (f.live === null ? <span className="muted">{m.picker.noLive}</span> : formatVersion(f.live.version)) },
    ];
    body = flows.length === 0 ? (
      <EmptyState title={m.picker.emptyTitle} action={<Link to="/builder" className="btn sm">{m.picker.toBuilder}</Link>}>{m.picker.emptyBody}</EmptyState>
    ) : (
      <>
        <input className="in builder-picker-find" type="search" aria-label={m.picker.find} placeholder={m.picker.find} value={find} onChange={(e) => { setFind(e.target.value); }} />
        <Table label={m.picker.title} columns={columns} rows={rows} getRowId={(f) => f.name} empty={<EmptyState title={m.picker.noMatch} />} />
      </>
    );
  }
  return (
    <>
      <PageHeader title={m.picker.title} />
      <div className="builder-picker">
        <div className="builder-picker-list">{body}</div>
        <aside className="builder-picker-side"><EmptyState title={m.picker.pickTitle}>{m.picker.pickBody} <Link to="/builder">{m.picker.toBuilder}</Link>.</EmptyState></aside>
      </div>
    </>
  );
}
