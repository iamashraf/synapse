import { useState } from 'react';
import { isApiError } from '@/api';
import { useCan } from '@/auth';
import { Banner, Button, ConfirmDialog, EmptyState, formatDate, IdText, Panel, Pill, SkeletonRows, UntrustedText, useParams, useRouter } from '@/ui';
import { messages as m } from './messages';
import { AudiencePill, StatusPill } from './pills';
import { Problem } from './Problem';
import { useApprove, useDocument, useReject, type DocDetail } from './queries';
import './documents.css';

type Open = 'approve' | 'reject' | null;

function Failure({ error }: { readonly error: unknown }) {
  return (
    <Banner tone="danger" title={isApiError(error) && error.code === 'outcome_unknown' ? m.detail.unknownTitle : m.detail.failedTitle}>
      {isApiError(error) && error.serverMessage !== undefined ? <UntrustedText text={error.serverMessage} srLabel="Server message: " /> : m.upload.notIt}
      {isApiError(error) && error.ref !== undefined && <> <IdText value={error.ref} label="reference" copy /></>}
    </Banner>
  );
}

function Detail({ d, back }: { readonly d: DocDetail; readonly back: () => void }) {
  const can = useCan();
  const approve = useApprove();
  const reject = useReject();
  const [open, setOpen] = useState<Open>(null);
  const [done, setDone] = useState<string | null>(null);
  const actionable = d.status === 'draft' && !d.builtin && can('document.approve');
  const close = () => { setOpen(null); approve.reset(); reject.reset(); };
  return (
    <div className="dc-cols">
      <div className="dc-aside">
        <Panel title={m.detail.preview} actions={<Pill tone="warning">{m.detail.untrusted}</Pill>}>
          <p className="sm muted">{m.detail.previewNote}</p>
          <p className="dc-preview"><UntrustedText text={d.preview} /></p>
        </Panel>
        {done !== null && <div aria-live="polite"><Banner tone="verified" title={done}>{m.detail.approvedNote}</Banner></div>}
      </div>
      <div className="dc-aside">
        <Panel title={m.detail.facts}>
          <dl className="dc-kv">
            <dt>{m.detail.labels.id}</dt><dd className="mono">{d.id}</dd>
            <dt>{m.detail.labels.audience}</dt><dd><AudiencePill audience={d.audience} /></dd>
            <dt>{m.detail.labels.date}</dt><dd className="mono">{formatDate(d.effective_date, { timeZone: 'UTC' })}</dd>
            <dt>{m.detail.labels.approver}</dt><dd>{d.status === 'draft' ? m.detail.pending : <UntrustedText text={d.approved_by} />}</dd>
            <dt>{m.detail.labels.sections}</dt><dd className="mono">{d.sections}</dd>
            <dt>{m.detail.labels.chars}</dt><dd className="mono">{d.chars.toLocaleString('en-GB')}</dd>
            <dt>{m.detail.labels.hash}</dt><dd className="mono">{d.sha256.slice(0, 16)}</dd>
          </dl>
        </Panel>
        <Panel title={d.status === 'draft' ? m.status.draft : m.status.approved}>
          <p className="sm">{d.builtin ? m.detail.builtin : d.status === 'draft' ? m.detail.draftNote : m.detail.approvedNote}</p>
          {actionable && (
            <div className="row dc-pills dc-act">
              <Button variant="primary" onClick={() => { setOpen('approve'); }}>{m.detail.approve}</Button>
              <Button variant="danger" onClick={() => { setOpen('reject'); }}>{m.detail.reject}</Button>
            </div>
          )}
        </Panel>
      </div>
      <ConfirmDialog
        open={open === 'approve'}
        title={m.detail.approveTitle}
        consequence={m.detail.approveConsequence(m.audience[d.audience])}
        confirmLabel={m.detail.approveConfirm}
        requireText={d.id}
        busy={approve.isPending}
        problem={approve.error !== null && <Failure error={approve.error} />}
        onConfirm={() => { approve.mutate(d.id, { onSuccess: () => { setDone(m.detail.approvedDone); close(); } }); }}
        onCancel={close}
      />
      <ConfirmDialog
        open={open === 'reject'}
        tone="danger"
        title={m.detail.rejectTitle}
        consequence={m.detail.rejectConsequence}
        confirmLabel={m.detail.rejectConfirm}
        requireText={d.id}
        busy={reject.isPending}
        problem={reject.error !== null && <Failure error={reject.error} />}
        onConfirm={() => { reject.mutate(d.id, { onSuccess: () => { close(); back(); } }); }}
        onCancel={close}
      />
    </div>
  );
}

export default function DocumentDetailScreen() {
  const { doc } = useParams('/knowledge/documents/:doc');
  const { navigate } = useRouter();
  const query = useDocument(doc);
  const d = query.data;
  const goBack = () => { navigate('/knowledge/documents'); };
  const back = <a href="/knowledge/documents" onClick={(event) => { event.preventDefault(); goBack(); }}>{m.detail.back}</a>;
  return (
    <div className="dc">
      {!query.isError && back}
      {d && (
        <header className="row dc-head">
          <h1 className="mono">{d.id}</h1>
          <StatusPill status={d.status} />
          <AudiencePill audience={d.audience} />
          <span className="sm"><UntrustedText text={d.title} /></span>
        </header>
      )}
      {d ? <Detail d={d} back={goBack} /> : query.isError ? (
        <Problem error={query.error} onRetry={() => { void query.refetch(); }} missing={<EmptyState title={m.detail.notFound.title} action={back}>{m.detail.notFound.body}</EmptyState>} />
      ) : <SkeletonRows label={m.detail.loading} />}
    </div>
  );
}
