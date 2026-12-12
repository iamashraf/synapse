import { useId } from 'react';
import { isApiError } from '@/api';
import { Banner, Button, ErrorState, href, Link, Pill, SkeletonRows, UntrustedText } from '@/ui';
import { messages } from '../messages';
import { useDraft, useSubmitDraft } from '../queries';

const m = messages.review;

/** The whole saved draft, checked or not, and the first lifecycle step: submit it as a candidate. The rest is in Workflows. */
export function DraftReview({ kind, name }: { readonly kind: string; readonly name: string }) {
  const draft = useDraft(kind, name);
  const submit = useSubmitDraft(kind, name);
  const head = useId();
  const workflow = <Link to={href('/workflows/:kind/:name', { kind, name })}>{m.openWorkflow}</Link>;

  const failed = (e: unknown) => {
    const s = isApiError(e) ? e.status : undefined;
    return s === 412 ? m.stale : s === 400 ? m.invalid : s === 409 ? m.conflict : s === 403 ? m.forbidden : m.failed;
  };

  let body;
  if (draft.data) {
    const d = draft.data;
    const v = d.validation;
    body = (
      <>
        <div className="row">
          <span className="sm">{m.rev(d.rev)}</span>
          <Pill tone={v === null ? 'unverified' : v.ok ? 'verified' : 'danger'}>{v === null ? m.unchecked : v.ok ? m.valid : m.issues(v.issues.length)}</Pill>
          <span className="xs muted">{d.activeVersion === null ? m.noActive : m.active(d.activeVersion)}</span>
        </div>
        {v !== null && v.issues.length > 0 && (
          <ul className="sm">{v.issues.map((i, n) => <li key={`${i.code}-${String(n)}`}><UntrustedText text={i.message} /> <code className="xs">{i.code}</code></li>)}</ul>
        )}
        <pre className="builder-draft-body xs" tabIndex={0} aria-label={m.bodyLabel}><UntrustedText text={JSON.stringify(d.body, null, 2)} /></pre>
        <p className="sm muted">{m.gate}</p>
        {submit.data ? (
          <Banner tone="verified" title={m.submitted(submit.data.version)}>{m.notLive} {workflow}</Banner>
        ) : d.waitingVersion !== null ? (
          <Banner tone="unverified" title={m.waiting(d.waitingVersion)}>{m.notLive} {workflow}</Banner>
        ) : (
          <div className="row">
            <Button variant="primary" loading={submit.isPending} onClick={() => { submit.mutate(d.rev); }}>{submit.isPending ? m.submitting : m.submit}</Button>
          </div>
        )}
        {submit.isError && <Banner tone="danger" title={failed(submit.error)}>{isApiError(submit.error) && submit.error.ref !== undefined && messages.ref(submit.error.ref)}</Banner>}
      </>
    );
  } else if (draft.isError) {
    body = <ErrorState title={m.loadFailed} reference={isApiError(draft.error) ? draft.error.ref : undefined} onRetry={() => { void draft.refetch(); }} />;
  } else {
    body = <SkeletonRows label={m.loading} />;
  }

  return (
    <section className="builder-draft" aria-labelledby={head}>
      <h4 id={head}>{m.title(name)}</h4>
      {body}
    </section>
  );
}
