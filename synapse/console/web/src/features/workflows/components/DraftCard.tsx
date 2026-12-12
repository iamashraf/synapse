import { useMutation } from '@tanstack/react-query';
import { request } from '@/api';
import { Can, useGuard } from '@/auth';
import { useRef, useState } from 'react';
import { Banner, Button, ConfirmDialog, Panel, Pill, formatVersion, useToast } from '@/ui';
import { messages } from '../messages';
import { IssueList, Problem } from '../Problem';
import { ifMatch, studioEndpoints, useRefresh, type Detail } from '../queries';
import { when } from '../format';
import { Person } from '../../people/Person';

const m = messages.draft;

/** The working draft: test it (nothing saved but the result), then publish it as a new version that cannot change. */
export function DraftCard({ detail, unsaved = false, onPublished }: { readonly detail: Detail; readonly unsaved?: boolean; readonly onPublished: (version: string) => void }) {
  const guard = useGuard();
  const refresh = useRefresh();
  const { push } = useToast();
  const { kind, name, draft } = detail;
  const test = useMutation({
    mutationFn: () => guard(() => request(studioEndpoints.draftTest, { params: { kind, name } })),
    onSettled: () => refresh(),
  });
  // One key per publish intent: a retry after a failure repeats it, so the server can treat it as the same publish.
  const publishKey = useRef<string | null>(null);
  const publish = useMutation({
    mutationFn: (rev: number) => guard(() => request(studioEndpoints.publish, { params: { kind, name }, headers: { ...ifMatch(rev), 'Idempotency-Key': (publishKey.current ??= crypto.randomUUID()) } })),
    onSuccess: async (v) => {
      publishKey.current = null;
      await refresh();
      push({ tone: 'success', title: m.published(formatVersion(v.version)), body: m.publishedBody });
      onPublished(v.version);
    },
  });

  const [confirming, setConfirming] = useState(false);
  const discard = useMutation({
    mutationFn: (rev: number) => guard(() => request(studioEndpoints.discardDraft, { params: { kind, name }, headers: ifMatch(rev) })),
    onSuccess: async () => {
      setConfirming(false);
      await refresh();
      push({ tone: 'success', title: m.discarded(name) });
    },
  });

  if (draft === null) {
    return <Panel title={m.title}><p className="muted">{m.none}</p></Panel>;
  }
  const blocked = unsaved ? { disabledReason: m.saveFirst, reasonAs: 'tooltip' as const } : {};
  const last = draft.lastValidation;
  const result = test.data;
  return (
    <Panel title={m.title} actions={<Pill tone="unverified" icon="file">{m.rev(draft.rev)}</Pill>}>
      <div className="wf-card">
        <p className="sm muted">{m.updated(when(draft.updatedAt))} <Person id={draft.updatedBy} /></p>
        <p className="sm">{last === undefined ? m.validationNone : last.ok ? m.validationOk : m.validationBad(last.issues.length)}</p>
        {result !== undefined && (
          result.ok ? (
            <Banner tone="verified" title={m.tested}>{result.walk !== undefined && m.walk(result.walk.edgesCovered, result.walk.edges)}</Banner>
          ) : (
            <Banner tone="danger" title={m.issuesTitle(result.issues.length)}>
              <IssueList issues={result.issues} />
            </Banner>
          )
        )}
        {result?.walk !== undefined && result.walk.issues.length > 0 && <Banner tone="warning" title={m.walkIssues(result.walk.issues)} />}
        {test.isError && <Problem error={test.error} />}
        {publish.isError && <Problem error={publish.error} />}
        <Can action="studio.build">
          <p className="sm muted">{unsaved ? m.saveFirst : m.publishNote}</p>
          <div className="row g2">
            <Button {...blocked} loading={test.isPending} onClick={() => { test.mutate(); }}>{test.isPending ? m.testing : m.test}</Button>
            <Button variant={unsaved ? 'default' : 'primary'} {...blocked} loading={publish.isPending} onClick={() => { publish.mutate(draft.rev); }}>{publish.isPending ? m.publishing : m.publish}</Button>
            <Button variant="danger" onClick={() => { setConfirming(true); }}>{m.discard}</Button>
          </div>
        </Can>
      </div>
      <ConfirmDialog
        open={confirming}
        title={m.discardTitle(name)}
        consequence={detail.versions.items.length === 0 ? m.discardNever : m.discardKeeps}
        confirmLabel={m.discard}
        tone="danger"
        requireText={name}
        busy={discard.isPending}
        problem={discard.isError ? <Problem error={discard.error} /> : null}
        onConfirm={() => { discard.mutate(draft.rev); }}
        onCancel={() => { setConfirming(false); discard.reset(); }}
      />
    </Panel>
  );
}
