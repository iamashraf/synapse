import { Fragment, useEffect, useRef, useState } from 'react';
import { isApiError } from '@/api';
import { useCan } from '@/auth';
import { Banner, Button, ConfirmDialog, EmptyState, Field, formatDate, formatDateTime, href, PageHeader, Panel, Pill, Select, SkeletonRows, UntrustedText, useMediaQuery, useParams, useRouter } from '@/ui';
import { Topics } from './DocumentsListScreen';
import { messages as m, type SyncState } from './messages';
import { AudiencePill, StatusPill, SyncPill } from './pills';
import { Failure } from './Failure';
import { Problem } from './Problem';
import { PurgeDialog } from './PurgeDialog';
import { PurgeResult } from './PurgeResult';
import { useApprove, useDocument, useDocumentList, usePurgeStatus, useReject, useWithdraw, type DocDetail } from './queries';
import './documents.css';

type Open = 'approve' | 'reject' | 'withdraw' | 'purge' | null;
interface Done { readonly title: string; readonly tone: 'verified' | 'warning' }

const NONE = '';

/** The approved uploads this draft may replace; the bank's own documents are read only. Shown only to someone who may withdraw. */
function useReplaceable(enabled: boolean) {
  const list = useDocumentList();
  return { rows: enabled ? (list.data?.documents ?? []).filter((r) => r.status === 'approved' && !r.builtin) : [], failed: enabled && list.isError };
}

function Detail({ d, back }: { readonly d: DocDetail; readonly back: () => void }) {
  const can = useCan();
  const { navigate } = useRouter();
  const approve = useApprove();
  const reject = useReject();
  const withdraw = useWithdraw();
  const [open, setOpen] = useState<Open>(null);
  const [done, setDone] = useState<Done | null>(null);
  const actionable = d.status === 'draft' && !d.builtin && can('document.approve');
  const withdrawable = d.status === 'approved' && !d.builtin && can('document.withdraw');
  // a replaced edition a provider keeps reads withdrawn here too, so it is offered the purge the same way
  const purgeable = d.status === 'withdrawn' && !d.builtin && can('document.purge');
  const progress = usePurgeStatus(d.id, d.status === 'purged' && can('document.read'));
  const replaceable = useReplaceable(actionable && can('document.withdraw'));
  const [replaces, setReplaces] = useState(NONE);
  // Once the server answers, the button shows the real sync state for a moment before the dialog closes (no pause under reduced motion).
  const [landed, setLanded] = useState<{ readonly kind: 'approve' | 'withdraw'; readonly state: SyncState } | null>(null);
  const still = useMediaQuery('(prefers-reduced-motion: reduce)');
  const pause = useRef<number | undefined>(undefined);
  useEffect(() => () => { window.clearTimeout(pause.current); }, []);
  // The pause must not close a different dialog the reader has since opened.
  const openRef = useRef<Open>(null);
  useEffect(() => { openRef.current = open; }, [open]);
  const settleThen = (kind: 'approve' | 'withdraw', state: SyncState, apply: () => void) => {
    const finish = () => { apply(); if (openRef.current === kind) close(); };
    if (still) { finish(); return; }
    setLanded({ kind, state });
    pause.current = window.setTimeout(() => { setLanded(null); finish(); }, 900);
  };
  const stages = (withdrawn: boolean) => ({ steps: [m.progress.sending, landed === null ? m.progress.placeholder : m.progress.landed(landed.state, withdrawn)], step: landed === null ? 0 : 1, reserve: m.progress.reserve });
  const landing = (kind: 'approve' | 'withdraw') => landed?.kind === kind && open === kind;
  const close = () => { setOpen(null); setReplaces(NONE); approve.reset(); reject.reset(); withdraw.reset(); };
  return (
    <div className="dc-cols">
      <div className="dc-aside">
        <Panel title={m.detail.preview} actions={<Pill tone="warning">{m.detail.untrusted}</Pill>}>
          <p className="sm muted">{m.detail.previewNote}</p>
          <p className="dc-preview"><UntrustedText text={d.preview} /></p>
        </Panel>
        {done !== null && <div aria-live="polite"><Banner tone={done.tone} title={done.title} /></div>}
      </div>
      <div className="dc-aside">
        <Panel title={m.detail.facts}>
          <dl className="dc-kv">
            <dt>{m.detail.labels.id}</dt><dd className="mono">{d.id}</dd>
            <dt>{m.detail.labels.audience}</dt><dd><AudiencePill audience={d.audience} /></dd>
            <dt>{m.detail.labels.topics}</dt><dd><Topics tags={d.tags} /></dd>
            <dt>{m.detail.labels.date}</dt><dd className="mono">{formatDate(d.effective_date, { timeZone: 'UTC' })}</dd>
            <dt>{m.detail.labels.approver}</dt><dd>{d.status === 'draft' ? m.detail.pending : <UntrustedText text={d.approved_by} />}</dd>
            {d.status === 'purged' && <><dt>{m.detail.labels.purgedOn}</dt><dd className="mono">{d.purged_at === undefined ? m.detail.notRecorded : formatDateTime(d.purged_at, { timeZone: 'UTC' })}</dd></>}
            {(d.status === 'withdrawn' || d.status === 'purged') && <>
              <dt>{m.detail.labels.withdrawnBy}</dt><dd>{d.withdrawn_by === null ? m.detail.notRecorded : <UntrustedText text={d.withdrawn_by} />}</dd>
              <dt>{m.detail.labels.withdrawnOn}</dt><dd className="mono">{d.withdrawn_at === null ? m.detail.notRecorded : formatDateTime(d.withdrawn_at, { timeZone: 'UTC' })}</dd>
              {d.superseded_by !== null && <>
                <dt>{m.detail.labels.replacedBy}</dt>
                <dd><a className="mono" href={href('/knowledge/documents/:doc', { doc: d.superseded_by })}
                  onClick={(e) => { e.preventDefault(); if (d.superseded_by !== null) navigate(href('/knowledge/documents/:doc', { doc: d.superseded_by })); }}>{d.superseded_by}</a></dd>
              </>}
            </>}
            <dt>{m.detail.labels.sections}</dt><dd className="mono">{d.sections}</dd>
            <dt>{m.detail.labels.chars}</dt><dd className="mono">{d.chars.toLocaleString('en-GB')}</dd>
            <dt>{m.detail.labels.hash}</dt><dd className="mono">{d.sha256.slice(0, 16)}</dd>
          </dl>
        </Panel>
        <Panel title={m.status[d.status]}>
          <p className="sm">{d.builtin ? m.detail.builtin : d.status === 'draft' ? m.detail.draftNote : d.status === 'purged' ? m.detail.purgedNote : d.status === 'withdrawn' ? m.detail.withdrawnNote[d.sync.state] : m.detail.approvedNote[d.sync.state]}</p>
          {d.sync.providers.length > 0 && (
            <dl className="dc-kv">
              {d.sync.providers.map((p) => (
                <Fragment key={p.provider}>
                  <dt className="mono">{m.sync.providerLabel(p.provider)}</dt>
                  <dd>
                    <SyncPill state={p.state} status={d.status} superseded={d.superseded_by !== null} />
                    {p.code !== undefined && <span className="sm"> {m.sync.code(p.code)}</span>}
                    {p.index_version !== undefined && <span className="sm muted mono"> {m.sync.version} {p.index_version}</span>}
                  </dd>
                </Fragment>
              ))}
            </dl>
          )}
          {actionable && (
            <div className="row dc-pills dc-act">
              <Button variant="primary" onClick={() => { setOpen('approve'); }}>{m.detail.approve}</Button>
              <Button variant="danger" onClick={() => { setOpen('reject'); }}>{m.detail.reject}</Button>
            </div>
          )}
          {d.status === 'purged' && can('document.read') && (progress.data !== undefined ? <PurgeResult p={progress.data} /> : progress.isError ? <p className="sm muted">{m.purge.progressFailed}</p> : null)}
          {purgeable && <div className="row dc-pills dc-act"><Button variant="danger" onClick={() => { setOpen('purge'); }}>{m.purge.action}</Button></div>}
          {withdrawable && <div className="row dc-pills dc-act"><Button variant="danger" onClick={() => { setOpen('withdraw'); }}>{m.detail.withdraw}</Button></div>}
        </Panel>
      </div>
      {open === 'purge' && <PurgeDialog id={d.id} onClose={close} />}
      <ConfirmDialog
        open={open === 'approve'}
        title={m.detail.approveTitle}
        consequence={replaces === NONE ? m.detail.approveConsequence(m.audience[d.audience]) : m.detail.editionConsequence(m.audience[d.audience], replaces)}
        confirmLabel={replaces === NONE ? m.detail.approveConfirm : m.detail.editionConfirm}
        tone={replaces === NONE ? 'default' : 'danger'}
        requireText={d.id}
        busy={approve.isPending || landing('approve')}
        progress={stages(false)}
        problem={approve.error !== null && <Failure error={approve.error} fallback={m.detail.fallback.approve} />}
        onConfirm={() => {
          const old = replaces === NONE ? undefined : replaces;
          approve.mutate({ id: d.id, supersedes: old }, {
            onSuccess: (r) => { settleThen('approve', r.sync.state, () => { setDone({ title: old === undefined ? m.detail.approvedDone(r.sync.state) : m.detail.editionDone(old, r.sync.state), tone: r.sync.state === 'failed' ? 'warning' : 'verified' }); }); },
            onError: (e) => { if (isApiError(e) && e.code === 'edition_needs_attention') { setDone({ title: e.serverMessage ?? m.detail.approvedDone('none'), tone: 'warning' }); close(); } },
          });
        }}
        onCancel={close}
      >
        {replaceable.failed && <Banner tone="warning" title={m.detail.replacesFailed}>{m.detail.replacesFailedBody}</Banner>}
        {(replaceable.rows.length > 0 || replaces !== NONE) && (
          <Field label={m.detail.replaces} hint={m.detail.replacesHint}>
            {(f) => <Select {...f} value={replaces} onValueChange={setReplaces}
              // the chosen one stays offered: after a result not known it may already read as withdrawn, and a retry must say so
              options={[{ value: NONE, label: m.detail.replacesNone }, ...[...new Set([...replaceable.rows.map((r) => r.id), ...(replaces === NONE ? [] : [replaces])])].map((id) => ({ value: id, label: id }))]} />}
          </Field>
        )}
      </ConfirmDialog>
      <ConfirmDialog
        open={open === 'reject'}
        tone="danger"
        title={m.detail.rejectTitle}
        consequence={m.detail.rejectConsequence}
        confirmLabel={m.detail.rejectConfirm}
        requireText={d.id}
        busy={reject.isPending}
        problem={reject.error !== null && <Failure error={reject.error} fallback={m.detail.fallback.reject} />}
        onConfirm={() => { reject.mutate(d.id, { onSuccess: () => { close(); back(); } }); }}
        onCancel={close}
      />
      <ConfirmDialog
        open={open === 'withdraw'}
        tone="danger"
        title={m.detail.withdrawTitle}
        consequence={m.detail.withdrawConsequence}
        confirmLabel={m.detail.withdrawConfirm}
        requireText={d.id}
        busy={withdraw.isPending || landing('withdraw')}
        progress={stages(true)}
        hold
        problem={withdraw.error !== null && <Failure error={withdraw.error} fallback={m.detail.fallback.withdraw} />}
        onConfirm={() => {
          withdraw.mutate(d.id, {
            onSuccess: (r) => { settleThen('withdraw', r.sync.state, () => { setDone({ title: m.detail.withdrawnDone(r.sync.state), tone: r.sync.state === 'failed' ? 'warning' : 'verified' }); }); },
            onError: (e) => { if (isApiError(e) && e.code === 'withdrawn_needs_attention') { setDone({ title: e.serverMessage ?? m.detail.withdrawnDone('none'), tone: 'warning' }); close(); } },
          });
        }}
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
      {d ? (
        <PageHeader back={back} title={<span className="mono">{d.id}</span>} status={<><StatusPill status={d.status} purgedAt={d.purged_at} superseded={d.superseded_by !== null} /><AudiencePill audience={d.audience} /></>}>
          <UntrustedText text={d.title} />
        </PageHeader>
      ) : !query.isError && back}
      {d ? <Detail d={d} back={goBack} /> : query.isError ? (
        <Problem error={query.error} onRetry={() => { void query.refetch(); }} missing={<EmptyState title={m.detail.notFound.title} action={back}>{m.detail.notFound.body}</EmptyState>} />
      ) : <SkeletonRows label={m.detail.loading} />}
    </div>
  );
}
