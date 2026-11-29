import { useId, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { isApiError, request } from '@/api';
import { StepUpCancelled, useGuard } from '@/auth';
import { Banner, Button, ConfirmDialog, Field, Input, RadioGroup, formatVersion, useToast } from '@/ui';
import { messages } from './messages';
import { REASON_MAX, REASON_MIN, ifMatch, promptsEndpoints, useRefresh, type Detail, type Version } from './queries';

const m = messages.problem;

/** One banner for a failed release. A cancelled step-up shows nothing: the person chose not to go on. */
export function Problem({ error }: { readonly error: unknown }) {
  const refresh = useRefresh();
  if (error === null || error === undefined || error instanceof StepUpCancelled) return null;
  const ref = isApiError(error) && error.ref !== undefined ? m.ref(error.ref) : null;
  if (!isApiError(error)) return <Banner tone="danger" title={m.other}>{ref}</Banner>;
  const detail = error.details?.['problem'];
  const why = typeof detail === 'string' ? <span className="mono">{detail}</span> : null;
  const { code, status } = error;
  if (code === 'stale_version' || status === 412) {
    return <Banner tone="danger" title={m.stale} action={<Button size="sm" onClick={() => { void refresh(); }}>{m.reload}</Button>}>{ref}</Banner>;
  }
  const title = code === 'gate_refused' ? m.gate
    : code === 'approval_missing' ? m.approval
    : code === 'rollback_refused' ? m.rollbackRefused
    : code === 'registry_read_only' ? m.readOnly
    : code === 'step_up_required' ? m.stepUp
    : status === 429 ? m.throttled
    : status === 403 ? m.forbidden
    : m.other;
  return <Banner tone="danger" title={title}>{why} {ref}</Banner>;
}

export type ReleaseKind = 'promote' | 'request' | 'approve' | 'rollback';

/**
 * The confirm step of a release: a short reason (and, for a rollback, what happens to the active version), then one
 * guarded request. Step-up may ask for the password and send the same request once more, so the body is fixed before
 * the guard runs: the grant binds its bytes. Keep it mounted with `open` false after closing, so focus goes back.
 */
export function ReleaseDialog({ kind, detail, version, open, onClose, onAwaiting }: {
  readonly kind: ReleaseKind; readonly detail: Detail; readonly version: Version; readonly open: boolean;
  readonly onClose: () => void; readonly onAwaiting: () => void;
}) {
  const guard = useGuard();
  const refresh = useRefresh();
  const { push } = useToast();
  const outcomeLabel = useId();
  const [reason, setReason] = useState('');
  const [outcome, setOutcome] = useState<'retired' | 'rejected'>('retired');
  const label = formatVersion(version.version);
  const p = messages.promote;
  const rb = messages.rollback;
  const to = detail.rollback.to === null ? '' : formatVersion(detail.rollback.to);
  const requester = version.approval?.requestedBy.join(', ') ?? '';
  const text = kind === 'rollback'
    ? { title: rb.title(label), body: rb.body(label, to), confirm: rb.label }
    : kind === 'request' ? { title: p.titleRequest(label), body: p.bodyRequest(label), confirm: p.request }
    : kind === 'approve' ? { title: p.titleApprove(label), body: p.bodyApprove(label, requester), confirm: p.approve }
    : { title: p.title(label), body: p.body(label, detail.active === null ? null : formatVersion(detail.active)), confirm: p.label };
  const go = useMutation({
    mutationFn: () => {
      const params = { agent: detail.agent, v: version.version };
      const headers = ifMatch(version.sha256);
      const why = reason.trim();
      return guard(() => (kind === 'rollback'
        ? request(promptsEndpoints.rollback, { params, headers, body: { reason: why, outcome } })
        : request(promptsEndpoints.promote, { params, headers, body: { reason: why } })));
    },
    onSuccess: async (answer) => {
      await refresh();
      if (answer.status === 'awaiting_approval') onAwaiting();
      else push({ tone: 'success', title: kind === 'rollback' ? rb.done(formatVersion(answer.toVersion ?? to)) : p.released(label) });
      onClose();
    },
    onError: () => { void refresh(); },
  });
  const short = reason.trim().length < REASON_MIN;
  return (
    <ConfirmDialog
      open={open}
      title={text.title}
      consequence={text.body}
      confirmLabel={text.confirm}
      tone={kind === 'rollback' ? 'danger' : 'default'}
      busy={go.isPending}
      problem={go.isError ? <Problem error={go.error} /> : null}
      {...(short ? { disabledReason: messages.reason.short } : {})}
      onConfirm={() => { go.mutate(); }}
      onCancel={onClose}
    >
      <Field label={messages.reason.label} hint={messages.reason.hint}>
        {(control) => <Input {...control} value={reason} maxLength={REASON_MAX} autoComplete="off" onChange={(e) => { setReason(e.target.value); }} />}
      </Field>
      {kind === 'rollback' && (
        <div className="field">
          <span id={outcomeLabel}>{rb.outcome}</span>
          <RadioGroup labelledBy={outcomeLabel} value={outcome} onChange={setOutcome}
            options={[{ value: 'retired', label: rb.retired }, { value: 'rejected', label: rb.rejected }]} />
        </div>
      )}
    </ConfirmDialog>
  );
}
