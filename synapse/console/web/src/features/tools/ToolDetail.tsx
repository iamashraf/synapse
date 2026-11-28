import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { isApiError, request } from '@/api';
import { Can, rolesFor, roleName, useMe } from '@/auth';
import { isLiveStale, useLiveState } from '@/live';
import { Banner, Button, ConfirmDialog, ErrorState, Field, ForbiddenNotice, IdText, Input, Panel, SkeletonRows, Table, useToast, type Column } from '@/ui';
import { messages } from './messages';
import { canaryKey, toolsEndpoints, useAudit, useCanary, type AuditRow, type CanarySetting, type Tool } from './queries';

const m = messages.canary;
const CALL_ID = /^[\x21-\x7e]{1,64}$/;
const splitIds = (text: string) => text.split(/[\n,]/).map((x) => x.trim()).filter(Boolean);

/** The allow-list (GET always, PUT only for tools.transition) and the audit trail of one tool. */
export default function ToolDetail({ tool, onClose }: { readonly tool: Tool; readonly onClose: () => void }) {
  return (
    <section aria-label={messages.detail.region(tool.title)} className="tools-detail">
      <Panel title={tool.title} actions={<Button size="sm" onClick={onClose}>{messages.detail.close}</Button>}>
        <CanaryPanel tool={tool} />
        <AuditPanel tool={tool} />
      </Panel>
    </section>
  );
}

function CanaryPanel({ tool }: { readonly tool: Tool }) {
  const query = useCanary(tool.name);
  const me = useMe();
  let body;
  if (query.isError) {
    body = <ErrorState title={m.error.title} onRetry={() => { void query.refetch(); }}>{m.error.body}</ErrorState>;
    if (isApiError(query.error) && query.error.forbidden) body = <ForbiddenNotice what={messages.forbiddenWhat} needed={rolesFor('tools.read')} yours={roleName(me.role)} />;
  } else if (!query.data) body = <SkeletonRows label={m.loading} />;
  else body = (
    <>
      <p>{m.current(query.data.share, query.data.calls.length)}</p>
      <Can action="tools.transition"><CanaryForm key={JSON.stringify(query.data)} tool={tool} stored={query.data} /></Can>
    </>
  );
  return (
    <div>
      <h3>{m.title}</h3>
      <p className="tools-note">{m.intro}</p>
      {body}
    </div>
  );
}

function CanaryForm({ tool, stored }: { readonly tool: Tool; readonly stored: CanarySetting }) {
  const client = useQueryClient();
  const { push } = useToast();
  const [share, setShare] = useState(String(stored.share));
  const [calls, setCalls] = useState(stored.calls.join('\n'));
  const [dialog, setDialog] = useState<{ readonly open: boolean; readonly n: number } | null>(null);
  const [problem, setProblem] = useState<{ title: string; body: string; ref?: string } | null>(null);
  const ids = splitIds(calls);
  const shareOk = /^\d{1,3}$/.test(share) && Number(share) <= 100;
  const callsOk = ids.length <= 50 && ids.every((x) => CALL_ID.test(x));
  const save = useMutation({
    mutationFn: () => request(toolsEndpoints.canarySet, { params: { name: tool.name }, body: { share: Number(share), calls: ids } }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: canaryKey(tool.name) });
      await client.invalidateQueries({ queryKey: [toolsEndpoints.audit.key] });
      push({ tone: 'success', title: m.saved(tool.title), body: messages.done(tool.title, '').body });
      setDialog((d) => d && { ...d, open: false });
    },
    onError: (error) => {
      const status = isApiError(error) ? error.status : undefined;
      const p = isApiError(error) && error.code === 'separation_of_duties' ? m.problem.own : status === 403 ? m.problem.forbidden : status === 409 ? m.problem.conflict : status === 422 ? m.problem.invalid : status === 404 ? m.problem.notFound : m.problem.other;
      setProblem({ ...p, ...(isApiError(error) && error.ref !== undefined ? { ref: error.ref } : {}) });
      if (status === 409 || status === 404) void client.invalidateQueries({ queryKey: canaryKey(tool.name) });
    },
  });
  const reason = tool.yours ? m.own : !shareOk ? m.badShare : !callsOk ? m.badCalls : undefined;
  return (
    <form className="tools-form" onSubmit={(e) => { e.preventDefault(); setProblem(null); setDialog((d) => ({ open: true, n: (d?.n ?? 0) + 1 })); }}>
      <Field label={m.share} hint={m.shareHint}>{(c) => <Input {...c} inputMode="numeric" value={share} maxLength={3} onChange={(e) => { setShare(e.target.value); }} />}</Field>
      <Field label={m.calls} hint={m.callsHint}>{(c) => <textarea {...c} value={calls} onChange={(e) => { setCalls(e.target.value); }} />}</Field>
      <div><Button type="submit" variant="primary" {...(reason === undefined ? {} : { disabledReason: reason })}>{m.save}</Button></div>
      {dialog && (
        <ConfirmDialog
          key={dialog.n}
          open={dialog.open}
          title={m.confirmTitle(tool.title)}
          consequence={m.consequence(Number(share), ids.length)}
          confirmLabel={m.confirm(tool.title)}
          busy={save.isPending}
          problem={problem && (
            <Banner tone="danger" title={problem.title}>
              {problem.body}{problem.ref !== undefined && <> {messages.dialog.reference} <IdText value={problem.ref} label="reference" copy /></>}
            </Banner>
          )}
          onConfirm={() => { save.mutate(); }}
          onCancel={() => { setDialog((d) => d && { ...d, open: false }); }}
        />
      )}
    </form>
  );
}

function AuditPanel({ tool }: { readonly tool: Tool }) {
  const a = messages.audit;
  const query = useAudit(tool.name);
  const me = useMe();
  const stale = isLiveStale(useLiveState().status);
  const columns: readonly Column<AuditRow>[] = [
    { id: 'ts', header: a.columns.ts, cell: (r) => <span className="mono tools-nowrap">{r.ts}</span> },
    { id: 'actor', header: a.columns.actor, cell: (r) => (r.actor === '' ? a.noActor : <span className="mono">{r.actor}</span>) },
    { id: 'action', header: a.columns.action, cell: (r) => <span className="mono">{r.action}</span> },
    { id: 'outcome', header: a.columns.outcome, cell: (r) => r.outcome },
    { id: 'reason', header: a.columns.reason, cell: (r) => (r.reason === null ? a.noReason : <span className="mono">{r.reason}</span>) },
  ];
  let body;
  if (query.isError) {
    body = <ErrorState title={a.error.title} onRetry={() => { void query.refetch(); }}>{a.error.body}</ErrorState>;
    if (isApiError(query.error) && query.error.forbidden) body = <ForbiddenNotice what={a.forbiddenWhat} needed={rolesFor('tools.read')} yours={roleName(me.role)} />;
  } else if (!query.data) body = <SkeletonRows label={a.loading} />;
  else if (query.data.items.length === 0) body = <p>{a.empty}</p>;
  else body = <Table label={a.label(tool.title)} columns={columns} rows={query.data.items} getRowId={(r) => `${query.data.items.indexOf(r)}-${r.ts}-${r.action}-${r.outcome}-${r.actor}`} stale={stale} />;
  return (
    <div>
      <h3>{a.title}</h3>
      <p className="tools-note">{a.note}</p>
      {body}
    </div>
  );
}
