import { isApiError } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { agentLabel, Banner, DroppedNote, EmptyState, ErrorState, ForbiddenNotice, Link, PageHeader, Panel, PanelErrorBoundary, Pill, SkeletonRows, Table, formatVersion, href, type Column } from '@/ui';
import { messages } from './messages';
import { useAgents, type AgentRow } from './queries';
import './prompts.css';

const m = messages.list;
export const agentPath = (agent: string) => href('/prompts/:agent', { agent });

/** Every prompt agent in the registry: what the registry holds, what calls run, and what waits for a person. */
export default function PromptsScreen() {
  return (
    <>
      <PageHeader title={messages.title}>{messages.intro}</PageHeader>
      <PanelErrorBoundary what="prompts"><AgentList /></PanelErrorBoundary>
    </>
  );
}

export function Flags({ pending, safety }: { readonly pending: boolean | null; readonly safety: boolean }) {
  if (pending !== true && !safety) return null;
  return (
    <span className="prompts-chips">
      {pending === true && <Pill tone="warning" icon="clock">{messages.pending}</Pill>}
      {safety && <Pill tone="locked" icon="lock">{messages.safety}</Pill>}
    </span>
  );
}

function AgentList() {
  const query = useAgents();
  const me = useMe();
  if (query.isError) {
    if (isApiError(query.error) && query.error.forbidden) return <ForbiddenNotice what={messages.forbiddenWhat} needed={rolesFor('prompts.read')} yours={roleName(me.role)} />;
    return <ErrorState title={messages.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(query.error) ? query.error.ref : undefined}>{messages.error.body}</ErrorState>;
  }
  if (!query.data) return <SkeletonRows label={messages.loading} />;
  const { agents, dropped, evidence, writable } = query.data;
  const columns: readonly Column<AgentRow>[] = [
    {
      id: 'agent', header: m.columns.agent, sortValue: (a) => a.agent,
      cell: (a) => <Link to={agentPath(a.agent)} className="mono prompts-nowrap" title={a.agent} aria-label={m.open(agentLabel(a.agent))}>{agentLabel(a.agent)}</Link>,
    },
    { id: 'active', header: m.columns.active, cell: (a) => (a.active === null ? <span className="muted">{messages.none}</span> : <span className="mono">{formatVersion(a.active)}</span>) },
    { id: 'running', header: m.columns.running, cell: (a) => (a.running === null ? <span className="muted">{m.unknown}</span> : <span className="mono">{formatVersion(a.running)}</span>) },
    { id: 'candidates', header: m.columns.candidates, align: 'end', cell: (a) => <span className="num">{a.candidates}</span> },
    { id: 'flags', header: m.columns.flags, cell: (a) => <Flags pending={a.pendingRollout} safety={a.safetyCritical} /> },
  ];
  return (
    <div className="prompts-stack">
      {!writable && <Banner tone="warning" title={messages.readOnly}>{messages.readOnlyBody}</Banner>}
      {evidence !== 'ok' && <p className="prompts-note sm">{messages.evidenceStatus[evidence]}</p>}
      <Panel title={m.title} body="flat">
        <Table
          label={m.tableLabel}
          columns={columns}
          rows={agents}
          getRowId={(a) => a.agent}
          rowAttrs={(a) => ({ 'data-testid': `prompts-row-${a.agent}` })}
          stickyFirstColumn
          empty={<EmptyState title={m.emptyTitle}>{m.emptyBody}</EmptyState>}
        />
        <DroppedNote count={dropped} />
      </Panel>
    </div>
  );
}
