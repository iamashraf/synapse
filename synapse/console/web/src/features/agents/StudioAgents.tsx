import { useMutation } from '@tanstack/react-query';
import { useState } from 'react';
import { isApiError, request, saveDraft, studioForm, useBlocks, type StudioSummary } from '@/api';
import { Can, StepUpCancelled, StepUpProvider, useCan, useGuard } from '@/auth';
import { Button, Dialog, DialogBody, DialogFooter, EmptyState, ErrorState, Field, Input, Link, Panel, Pill, SkeletonRows, Table, formatVersion, href, useMagnetic, useRouter, type Column } from '@/ui';
import { messages } from './messages';

const m = messages.studio;
const NAME = /^[a-z][a-z_]{0,31}$/;
const detailPath = (name: string) => href('/workflows/:kind/:name', { kind: 'agent', name });

function Stage({ o }: { readonly o: StudioSummary }) {
  if (o.live === null && o.test === null) {
    return <Pill tone="unverified">{o.latest === null ? m.draft : m.published(formatVersion(o.latest.version))}</Pill>;
  }
  return (
    <span className="ag-stage">
      {o.live !== null && <Pill tone="verified">{m.live(formatVersion(o.live.version))}</Pill>}
      {o.test !== null && o.test.version !== o.live?.version && <Pill tone="unverified" icon="flow">{m.test(formatVersion(o.test.version))}</Pill>}
    </span>
  );
}

/** The specialists built in the studio. Their create, test, publish and promote steps are the Workflows screens. */
export function StudioAgents() {
  const can = useCan();
  const query = useBlocks('agent', can('studio.read'));
  const [creating, setCreating] = useState(false);
  const magnet = useMagnetic<HTMLButtonElement>();
  if (!can('studio.read')) return null;
  const rows = query.data?.items.filter((o) => o.kind === 'agent') ?? [];
  const columns: readonly Column<StudioSummary>[] = [
    { id: 'title', header: m.columns.title, cell: (o) => <Link to={detailPath(o.name)}>{o.title ?? m.untitled}</Link> },
    { id: 'name', header: m.columns.name, cell: (o) => <span className="mono">{o.name}</span> },
    { id: 'stage', header: m.columns.stage, cell: (o) => <Stage o={o} /> },
  ];
  return (
    <>
      <Panel title={m.title} headingLevel={2} body="flat"
        actions={<Can action="studio.build"><Button ref={magnet} variant="primary" icon="plus" loading={query.isPending} onClick={() => { setCreating(true); }}>{m.create}</Button></Can>}>
        {query.isError ? <ErrorState title={m.error} onRetry={() => { void query.refetch(); }} />
          : !query.data ? <SkeletonRows label={m.loading} />
          : <Table label={m.tableLabel} columns={columns} rows={rows} getRowId={(o) => o.name} empty={<EmptyState title={m.emptyTitle}>{m.emptyBody}</EmptyState>} />}
      </Panel>
      <StepUpProvider>
        <Dialog open={creating} title={m.dialog} onClose={() => { setCreating(false); }}>
          <NewAgent taken={query.data?.items.map((o) => o.name) ?? []} onCancel={() => { setCreating(false); }} />
        </Dialog>
      </StepUpProvider>
    </>
  );
}

function NewAgent({ taken, onCancel }: { readonly taken: readonly string[]; readonly onCancel: () => void }) {
  const [name, setName] = useState('');
  const [problem, setProblem] = useState<string>();
  const guard = useGuard();
  const { navigate } = useRouter();
  const create = useMutation({
    mutationFn: () => guard(async () => {
      const params = { kind: 'agent', name };
      const { template } = await request(studioForm, { params });
      await request(saveDraft, { params, body: { body: template }, headers: { 'If-None-Match': '*' } });
    }),
    onSuccess: () => { navigate(detailPath(name)); },
  });
  return (
    <>
      <DialogBody>
        <form id="ag-new" noValidate onSubmit={(e) => {
      e.preventDefault();
      const wrong = !NAME.test(name) ? m.nameBad : taken.includes(name) ? m.nameTaken : undefined;
      setProblem(wrong);
      if (wrong === undefined) create.mutate();
        }}>
        <Field label={m.nameLabel} hint={m.nameHint} {...(problem === undefined ? {} : { error: problem })}>
          {(c) => <Input {...c} value={name} maxLength={32} autoComplete="off" autoFocus onChange={(e) => { setName(e.target.value); setProblem(undefined); }} />}
        </Field>
        </form>
        {create.isError && !(create.error instanceof StepUpCancelled) && (
          <p className="err" role="alert">{isApiError(create.error) && (create.error.status === 409 || create.error.status === 412) ? m.nameTaken : m.failed}</p>
        )}
      </DialogBody>
      <DialogFooter>
        <Button onClick={onCancel}>{m.cancel}</Button>
        <Button type="submit" form="ag-new" variant="primary" loading={create.isPending}>{m.confirm}</Button>
      </DialogFooter>
    </>
  );
}
