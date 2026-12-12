import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { isApiError, request } from '@/api';
import { rolesFor, roleName, useMe } from '@/auth';
import { isLiveStale, useLiveState } from '@/live';
import { Banner, Button, EmptyState, ErrorState, Field, ForbiddenNotice, formatDateTime, Input, PageHeader, Panel, Select, SkeletonRows, Table, timeMs, UntrustedText, type Column } from '@/ui';
import { NO_FILTER, OUTCOMES, PAGE, useAudit, verifyEndpoint, type AuditFilter, type AuditRow } from './queries';
import { auditMessages as m } from './messages';
import './AuditScreen.css';

const dash = (v: string | null) => (v === null || v === '' ? '-' : v);
const columns: readonly Column<AuditRow>[] = [
  { id: 'ts', header: m.columns.ts, nowrap: true, cell: (r) => <span className="mono" title={r.ts ?? undefined}>{r.ts !== null && timeMs(r.ts) !== null ? formatDateTime(r.ts) : r.ts ?? m.unknownTime}</span> },
  { id: 'actor', header: m.columns.actor, nowrap: true, cell: (r) => (r.actorName ? <span><UntrustedText text={r.actorName} /> <span className="mono hint">{dash(r.actor)}</span></span> : <span className="mono">{dash(r.actor)}</span>) }, // the id stays visible: a user may be named like a system actor
  { id: 'action', header: m.columns.action, nowrap: true, cell: (r) => <span className="mono">{dash(r.action)}</span> },
  { id: 'resource', header: m.columns.resource, nowrap: true, cell: (r) => <span className="mono">{dash(r.resource)}</span> },
  { id: 'outcome', header: m.columns.outcome, nowrap: true, cell: (r) => dash(r.outcome) },
  { id: 'reason', header: m.columns.reason, nowrap: true, cell: (r) => <span className="mono">{r.reason === null || r.reason === '' ? '-' : <UntrustedText text={r.reason} />}</span> },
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
  const rowIndex = new Map(q.data?.items.map((r, i) => [r, i]));

  let body;
  if (q.isError) {
    body = isApiError(e) && e.forbidden
      ? <ForbiddenNotice what={m.forbiddenWhat} needed={rolesFor('audit.read')} yours={roleName(me.roles)} />
      : <ErrorState title={m.errorTitle} onRetry={() => { void q.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>{m.errorBody}</ErrorState>;
  } else if (!q.data) body = <SkeletonRows label={m.loading} />;
  else if (q.data.items.length === 0) body = <EmptyState title={m.emptyTitle}>{Object.values(filter).every((v) => v === '') ? m.emptyNone : m.emptyFiltered}</EmptyState>;
  else {
    body = (
      <>
        <Table label={m.title} columns={columns} rows={q.data.items} getRowId={(r) => `${r.ts}-${dash(r.action)}-${dash(r.resource)}-${dash(r.actor)}-${String(rowIndex.get(r))}`} stale={stale} />
        {(total > PAGE || offset > 0) && <div className="audit-pager">
          <Button size="sm" {...(offset === 0 ? { disabledReason: m.firstPage } : {})} onClick={() => { setOffset(Math.max(0, offset - PAGE)); }}>{m.previous}</Button>
          <span aria-live="polite">{m.range(offset + 1, offset + q.data.items.length, total)}</span>
          <Button size="sm" {...(offset + PAGE >= total ? { disabledReason: m.lastPage } : {})} onClick={() => { setOffset(offset + PAGE); }}>{m.next}</Button>
        </div>}
      </>
    );
  }

  return (
    <div className="col g4">
      <PageHeader title={m.title} actions={<Button onClick={() => { verify.mutate(); }} loading={verify.isPending}>{m.verifyChain}</Button>}>
        {m.intro}
      </PageHeader>
      <div className="audit-verify" aria-live="polite">
        {verify.isError && <Banner tone="danger" title={m.verifyFailedTitle}>{m.verifyFailedBody}</Banner>}
        {v?.status === 'verified' && <Banner tone="verified" title={m.verifiedTitle}>{m.verifiedBody(v.rows, v.segments)}</Banner>}
        {v?.status === 'broken' && <Banner tone="danger" title={m.brokenTitle}>{m.brokenBody(v.code)}</Banner>}
        {v?.status === 'empty' && <Banner tone="unverified" title={m.emptyChainTitle}>{m.emptyChainBody}</Banner>}
        {v?.status === 'not_configured' && <Banner tone="unverified" title={m.notConfiguredTitle}>{m.notConfiguredBody}</Banner>}
      </div>
      {q.data?.refusals === 'unavailable' && <Banner tone="warning" title={m.refusalsHiddenTitle}>{m.refusalsHiddenBody}</Banner>}
      {q.data && q.data.chain !== 'ok' && q.data.chain !== 'off' && <Banner tone="warning" title={m.rowsHiddenTitle}>{q.data.chain === 'broken' ? m.rowsHiddenBroken : m.rowsHiddenUnreadable}</Banner>}
      <Panel title={m.rowsPanel} headingLevel={2}>
        <form className="audit-filters" role="search" aria-label={m.filterLabel} onSubmit={(ev) => { ev.preventDefault(); apply(draft); }}>
          <Field label={m.filters.actor}>{(c) => <Input {...c} value={draft.actor} maxLength={40} onChange={set('actor')} />}</Field>
          <Field label={m.filters.action}>{(c) => <Input {...c} value={draft.action} maxLength={80} onChange={set('action')} />}</Field>
          <Field label={m.filters.resource}>{(c) => <Input {...c} value={draft.resource} maxLength={80} onChange={set('resource')} />}</Field>
          <Field label={m.filters.callId} hint={m.callIdHint}>{(c) => <Input {...c} value={draft.callId} maxLength={32} pattern="[0-9a-fA-F]{32}" spellCheck={false} onChange={set('callId')} />}</Field>
          <Field label={m.filters.outcome}>{(c) => <Select {...c} value={draft.outcome} options={[{ value: '', label: m.any }, ...OUTCOMES.map((o) => ({ value: o, label: o }))]} onValueChange={(v) => { setDraft({ ...draft, outcome: v }); }} />}</Field>
          <div className="audit-buttons"><Button type="submit" variant="primary">{m.apply}</Button><Button onClick={() => { apply(NO_FILTER); }}>{m.clear}</Button></div>
        </form>
        {body}
      </Panel>
    </div>
  );
}
