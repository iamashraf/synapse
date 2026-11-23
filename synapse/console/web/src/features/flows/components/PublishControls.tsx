import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, request, type FlowVersionInfo, type PublishResult } from '@/api';
import { Can } from '@/auth';
import { Banner, Button, ConfirmDialog, Dialog, DialogBody, DialogFooter, Field, IdText, Input, Icon, UntrustedText, formatVersion, refusalLabel } from '@/ui';
import { messages } from '../messages';
import { publishProblem, type PublishProblem } from './publishProblem';

const m = messages.publish;
/** The server accepts a reason of 1 to 200 characters. */
const REASON_MAX = 200;

function Problem({ problem, title }: { readonly problem: PublishProblem; readonly title?: string }) {
  return (
    <Banner tone="danger" title={title ?? problem.title}>
      {problem.body}
      {problem.reasons !== undefined && (
        <ul>
          {problem.reasons.length === 0 ? <li>{m.problem.noReason}</li> : problem.reasons.map((r, i) => <li key={`${String(i)}-${r}`}>{refusalLabel(r)}</li>)}
        </ul>
      )}
      {problem.ref !== undefined && <> {m.problem.reference} <IdText value={problem.ref} label="reference" copy /></>}
    </Banner>
  );
}

interface Props {
  readonly flow: string;
  readonly info: FlowVersionInfo;
  /** Unsaved edits: publishing uses the saved version, so it waits. */
  readonly dirty: boolean;
}

/** Publish and Reject for one Draft version. Hidden unless the role may publish. */
export function PublishControls({ flow, info, dirty }: Props) {
  const queryClient = useQueryClient();
  const [dialog, setDialog] = useState<'publish' | 'reject' | null>(null);
  const [problem, setProblem] = useState<PublishProblem | null>(null);
  const [result, setResult] = useState<PublishResult | null>(null);
  const [reason, setReason] = useState('');
  const [missing, setMissing] = useState(false);
  const version = formatVersion(info.version);
  const params = { name: flow, version: info.version };
  const refresh = () => queryClient.invalidateQueries({ queryKey: apiQuery(endpoints.flows).queryKey });
  const close = () => { setDialog(null); setProblem(null); setMissing(false); };
  const publish = useMutation({
    mutationFn: () => request(endpoints.publishVersion, { params, body: { sha256: info.sha256 } }),
    onSuccess: async (done) => { await refresh(); close(); setResult(done); },
    onError: (error) => { setProblem(publishProblem(error)); },
  });
  const reject = useMutation({
    mutationFn: () => request(endpoints.rejectVersion, { params, body: { reason: reason.trim() } }),
    onSuccess: async () => { await refresh(); close(); },
    onError: (error) => { setProblem(publishProblem(error)); },
  });
  if (info.state !== 'candidate' && result === null) return null;
  const open = (which: 'publish' | 'reject') => { publish.reset(); reject.reset(); setProblem(null); setReason(''); setDialog(which); };
  return (
    <>
      {info.state === 'candidate' && (
        <Can action="flows.publish">
          <Button variant="primary" icon="check" {...(dirty ? { disabledReason: m.unsaved, reasonAs: 'tooltip' as const } : {})} onClick={() => { open('publish'); }}>{m.button(version)}</Button>
          <Button variant="danger" onClick={() => { open('reject'); }}>{messages.reject.button}</Button>
        </Can>
      )}
      <ConfirmDialog
        open={dialog === 'publish'}
        title={m.title(flow, version)}
        consequence={m.consequence(flow, version)}
        confirmLabel={m.confirm(version)}
        busy={publish.isPending}
        problem={problem && dialog === 'publish' ? <Problem problem={problem} /> : undefined}
        onConfirm={() => { publish.mutate(); }}
        onCancel={close}
      />
      <Dialog open={dialog === 'reject'} onClose={close} title={messages.reject.title(flow, version)} tone="danger">
        <DialogBody>
          <p>{messages.reject.consequence(flow, version)}</p>
          <Field label={messages.reject.reasonLabel} hint={messages.reject.reasonHint} {...(missing && reason.trim() === '' ? { error: messages.reject.reasonRequired } : {})}>
            {(control) => <Input {...control} autoComplete="off" maxLength={REASON_MAX} value={reason} onChange={(event) => { setReason(event.target.value); }} />}
          </Field>
          {problem && dialog === 'reject' && <Problem problem={problem} title={messages.reject.problem} />}
        </DialogBody>
        <DialogFooter>
          <Button onClick={close}>{messages.reject.cancel}</Button>
          <Button variant="danger-solid" loading={reject.isPending} onClick={() => { if (reason.trim() === '') setMissing(true); else reject.mutate(); }}>{messages.reject.confirm(version)}</Button>
        </DialogFooter>
      </Dialog>
      <Dialog open={result !== null} onClose={() => { setResult(null); }} title={result?.reload === 'pending' ? m.reloadPendingTitle : m.resultTitle(version)}>
        <DialogBody>
          {(result?.gate?.checks.length ?? 0) === 0 && <p>{m.noChecks}</p>}
          {result?.gate !== undefined && result.gate.checks.length > 0 && <ul aria-label={m.checksLabel}>
            {result.gate.checks.map((check, i) => (
              <li key={`${String(i)}-${check.name}`}>
                <Icon name={check.ok ? 'check' : 'x'} /> <UntrustedText text={check.name} /> <b>{check.ok ? m.passed : m.failed}</b>
                {check.detail !== '' && check.detail !== 'ok' && <> <UntrustedText text={check.detail} /></>}
              </li>
            ))}
          </ul>}
          {result?.gate?.ok === false && <p>{m.gateFailed}</p>}
        </DialogBody>
        <DialogFooter>
          <Button variant="primary" onClick={() => { setResult(null); }}>{m.close}</Button>
        </DialogFooter>
      </Dialog>
    </>
  );
}
