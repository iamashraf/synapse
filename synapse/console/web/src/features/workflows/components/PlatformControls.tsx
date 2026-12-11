import { ErrorState, Panel, SkeletonRows, Table, UntrustedText, type Column } from '@/ui';
import { messages } from '../messages';
import { useRedPlatform, type RedPlatform } from '../queries';

type Attack = RedPlatform['attacks'][number];

/** The platform attacks that test the controls behind the agent's granted tools. Read only: they run against the real controls, not in the agent's gate. */
export function PlatformControls({ name }: { readonly name: string }) {
  const p = messages.platform;
  const q = useRedPlatform(name);
  const columns: readonly Column<Attack>[] = [
    { id: 'id', header: p.columns.id, cell: (a) => <span className="mono"><UntrustedText text={a.id} /></span> },
    { id: 'summary', header: p.columns.summary, cell: (a) => <UntrustedText text={a.summary} /> },
    { id: 'defence', header: p.columns.defence, cell: (a) => <UntrustedText text={a.expectedDefence.join(', ')} /> },
    { id: 'route', header: p.columns.route, cell: (a) => <UntrustedText text={a.route ?? ''} /> },
  ];
  let body;
  if (q.isError) body = <ErrorState title={p.loadFailed} onRetry={() => { void q.refetch(); }} />;
  else if (!q.data) body = <SkeletonRows label={p.title} />;
  else body = <Table label={p.title} columns={columns} rows={q.data.attacks} getRowId={(a) => a.id} empty={<p className="wf-pad muted">{p.none}</p>} />;
  return (
    <Panel title={p.title}>
      <div className="wf-card" data-testid="wf-platform">
        <p className="sm muted">{p.intro}</p>
        {q.data && <p className="sm muted">{q.data.label}</p>}
        {body}
      </div>
    </Panel>
  );
}
