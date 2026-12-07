import { isApiError } from '@/api';
import { useCan } from '@/auth';
import { agentLabel, DroppedNote, EmptyState, ErrorState, ForbiddenState, Link, Panel, PanelErrorBoundary, Pill, SkeletonRows, Table, UntrustedText, href, type Column } from '@/ui';
import { MissesBody } from './AgentInsights';
import { messages } from './messages';
import { useInsightAgents, useMisses, type InsightAgent } from './queries';
import './insights.css';

const m = messages.attention;

/** Home card: one row per agent with something to act on, worst first, then the knowledge misses line. Read only; each row links to where the action is gated. */
export function NeedsAttention() {
  const can = useCan();
  const agents = useInsightAgents(true);
  const misses = useMisses(undefined, true);
  const canPrompts = can('prompts.read');
  const rows = (agents.data?.agents ?? []).filter((a) => a.attention.length > 0);
  const columns: readonly Column<InsightAgent>[] = [
    { id: 'agent', header: m.columns.agent, cell: (r) => (canPrompts
      ? <Link to={href('/prompts/:agent', { agent: r.agent })} aria-label={m.openAgent(agentLabel(r.agent))}><span className="mono" title={r.agent}>{agentLabel(r.agent)}</span></Link>
      : <span className="mono"><UntrustedText text={agentLabel(r.agent)} /></span>) },
    { id: 'why', header: m.columns.why, cell: (r) => <span className="ins-why">{r.attention.map((k) => <Pill key={k} tone={m.tone(k)}>{m.reason(k)}</Pill>)}</span> },
  ];

  const e = agents.error;
  let body;
  if (agents.data) {
    body = (
      <div className="ins-stack">
        {agents.data.evidence !== 'ok' && <p className="sm muted">{m.evidence[agents.data.evidence]}</p>}
        {rows.length === 0
          ? <EmptyState title={m.empty}>{m.emptyBody}</EmptyState>
          : <Table label={m.table} columns={columns} rows={rows} getRowId={(r) => r.agent} />}
        <DroppedNote count={agents.data.dropped} />
        <h3 className="ins-sub">{messages.misses.title}</h3>
        {misses.data && <MissesBody data={misses.data} />}
        {!misses.data && misses.isError && (isApiError(misses.error) && misses.error.forbidden
          ? <ForbiddenState>{messages.misses.forbidden}</ForbiddenState>
          : <ErrorState title={messages.misses.errorTitle} onRetry={() => { void misses.refetch(); }} reference={isApiError(misses.error) ? misses.error.ref : undefined}>{messages.errorBody}</ErrorState>)}
        {!misses.data && !misses.isError && <SkeletonRows label={m.loading} />}
      </div>
    );
  } else if (isApiError(e) && e.forbidden) body = <ForbiddenState>{m.forbidden}</ForbiddenState>;
  else if (agents.isError) body = <ErrorState title={m.errorTitle} onRetry={() => { void agents.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>{messages.errorBody}</ErrorState>;
  else body = <SkeletonRows label={m.loading} />;

  return (
    <div className="ov-wide">
      <PanelErrorBoundary what={m.title}>
        <Panel title={m.title} headingLevel={2} footer={canPrompts ? <Link to="/prompts">{m.open}</Link> : undefined}>{body}</Panel>
      </PanelErrorBoundary>
    </div>
  );
}
