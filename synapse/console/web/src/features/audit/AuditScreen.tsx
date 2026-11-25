import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { isApiError, request } from '@/api';
import { rolesFor, roleName, useMe } from '@/auth';
import { isLiveStale, useLiveState } from '@/live';
import { Banner, Button, EmptyState, ErrorState, Field, ForbiddenNotice, Input, PageHeader, Panel, Select, SkeletonRows, Table, type Column } from '@/ui';
import { NO_FILTER, OUTCOMES, PAGE, useAudit, verifyEndpoint, type AuditFilter, type AuditRow } from './queries';
import './AuditScreen.css';

const dash = (v: string | null) => (v === null || v === '' ? '-' : v);
const columns: readonly Column<AuditRow>[] = [
  { id: 'ts', header: 'Time', cell: (r) => <span className="mono audit-nowrap">{r.ts}</span> },
  { id: 'actor', header: 'Actor', cell: (r) => <span className="mono">{dash(r.actor)}</span> },
  { id: 'action', header: 'Action', cell: (r) => <span className="mono">{dash(r.action)}</span> },
  { id: 'resource', header: 'Resource', cell: (r) => <span className="mono">{dash(r.resource)}</span> },
  { id: 'outcome', header: 'Outcome', cell: (r) => dash(r.outcome) },
  { id: 'reason', header: 'Reason', cell: (r) => <span className="mono">{dash(r.reason)}</span> },
];

/** Admin and superuser: the console's audit rows and the tool-call chain, read only, newest first. */
export default function AuditScreen() {
  const me = useMe();
  const stale = isLiveStale(useLiveState().status);
  const [draft, setDraft] = useState<AuditFilter>(NO_FILTER);
  const [filter, setFilter] = useState<AuditFilter>(NO_FILTER);
  const [offset, setOffset] = useState(0);
  const q = useAudit(filter, offset);
  const verify = useMutation({ mutationFn: () => request(verifyEndpoint) });
  const set = (k: keyof AuditFilter) => (e: { target: { value: string } }) => { setDraft({ ...draft, [k]: e.target.value }); };
  const apply = (next: AuditFilter) => { setDraft(next); setFilter(next); setOffset(0); };
  const e = q.error;
  const v = verify.data;
  const total = q.data?.total ?? 0;

  let body;
  if (q.isError) {
    body = isApiError(e) && e.forbidden
      ? <ForbiddenNotice what="the audit log" needed={rolesFor('audit.read')} yours={roleName(me.role)} />
      : <ErrorState title="The audit log is not available" onRetry={() => { void q.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>Nothing was changed.</ErrorState>;
  } else if (!q.data) body = <SkeletonRows label="Loading the audit log" />;
  else if (q.data.items.length === 0) body = <EmptyState title="No audit rows">{filter === NO_FILTER ? 'Nothing has been recorded yet.' : 'No row matches these filters.'}</EmptyState>;
  else {
    body = (
      <>
        <Table label="Audit log" columns={columns} rows={q.data.items} getRowId={(r) => `${r.ts}-${dash(r.action)}-${dash(r.resource)}-${dash(r.actor)}-${String(q.data.items.indexOf(r))}`} stale={stale} />
        <div className="audit-pager">
          <Button size="sm" {...(offset === 0 ? { disabledReason: 'This is the first page' } : {})} onClick={() => { setOffset(Math.max(0, offset - PAGE)); }}>Previous page</Button>
          <span aria-live="polite">{`Rows ${String(offset + 1)} to ${String(offset + q.data.items.length)} of ${String(total)}`}</span>
          <Button size="sm" {...(offset + PAGE >= total ? { disabledReason: 'This is the last page' } : {})} onClick={() => { setOffset(offset + PAGE); }}>Next page</Button>
        </div>
      </>
    );
  }

  return (
    <div>
      <PageHeader title="Audit log" actions={<Button onClick={() => { verify.mutate(); }} loading={verify.isPending}>Verify chain</Button>}>
        Who did what, newest first. Values are masked. The tool-call chain is checked when you press Verify chain.
      </PageHeader>
      <div className="audit-verify" aria-live="polite">
        {verify.isError && <Banner tone="danger" title="The chain could not be checked.">Try again. Nothing was changed.</Banner>}
        {v?.status === 'verified' && <Banner tone="verified" title="Chain verified.">{`${String(v.rows)} rows in ${String(v.segments)} segments are intact.`}</Banner>}
        {v?.status === 'broken' && <Banner tone="danger" title="Chain broken.">{`The tool-call chain failed its check${v.code === null ? '' : ` (${v.code})`}. Its rows are hidden below.`}</Banner>}
        {v?.status === 'empty' && <Banner tone="unverified" title="No tool-call chain yet.">It starts with the first call after the agent starts.</Banner>}
        {v?.status === 'not_configured' && <Banner tone="unverified" title="No chain is set up on this server.">Only the console rows are shown.</Banner>}
      </div>
      {q.data?.refusals === 'unavailable' && <Banner tone="warning" title="Refused attempts from call-state are hidden.">Call-state could not be read. Other rows are shown.</Banner>}
      {q.data && q.data.chain !== 'ok' && q.data.chain !== 'off' && <Banner tone="warning" title="Tool-call rows are hidden.">{q.data.chain === 'broken' ? 'The chain failed its integrity check.' : 'The chain could not be read.'}</Banner>}
      <Panel title="Rows" headingLevel={2}>
        <form className="audit-filters" role="search" aria-label="Filter the audit log" onSubmit={(ev) => { ev.preventDefault(); apply(draft); }}>
          <Field label="Actor">{(c) => <Input {...c} value={draft.actor} maxLength={40} onChange={set('actor')} />}</Field>
          <Field label="Action">{(c) => <Input {...c} value={draft.action} maxLength={80} onChange={set('action')} />}</Field>
          <Field label="Resource">{(c) => <Input {...c} value={draft.resource} maxLength={80} onChange={set('resource')} />}</Field>
          <Field label="Outcome">{(c) => <Select {...c} value={draft.outcome} onChange={set('outcome')}><option value="">Any</option>{OUTCOMES.map((o) => <option key={o} value={o}>{o}</option>)}</Select>}</Field>
          <div className="audit-buttons"><Button type="submit" variant="primary">Apply filters</Button><Button onClick={() => { apply(NO_FILTER); }}>Clear</Button></div>
        </form>
        {body}
      </Panel>
    </div>
  );
}
