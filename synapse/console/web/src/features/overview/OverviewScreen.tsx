import type { ReactNode } from 'react';
import type { UseQueryResult } from '@tanstack/react-query';
import { isApiError, type Permission } from '@/api';
import { useCan } from '@/auth';
import { EmptyState, ErrorState, ForbiddenState, Grid, Link, PageHeader, Panel, PanelErrorBoundary, Pill, SkeletonRows, Table, UntrustedText, formatDateTime, type Column, type Tone } from '@/ui';
import { messages } from './messages';
import { useHealth, useOverviewAgents, useOverviewAudit, useOverviewCost, useOverviewFlows, useOverviewLines, useOverviewReviews, type OverviewAudit } from './queries';
import './OverviewScreen.css';

/** GET /api/reviews lists only the latest 50 finished calls, so 50 means "50 or more". */
const REVIEW_CAP = 50;

interface CardProps<T> {
  readonly title: string;
  readonly to: string;
  readonly page: string;
  readonly q: UseQueryResult<T>;
  /** Null when the data is empty: the card shows the empty state instead of the figure. */
  readonly empty?: { readonly title: string; readonly body: string } | null;
  readonly wide?: boolean;
  readonly children: (data: T) => ReactNode;
}

/** One card: the four states in one place so every card behaves the same. */
function Card<T>({ title, to, page, q, empty = null, wide = false, children }: CardProps<T>) {
  const e = q.error;
  let body: ReactNode;
  if (q.data !== undefined) body = empty ? <EmptyState title={empty.title}>{empty.body}</EmptyState> : children(q.data);
  else if (q.isError) {
    body = isApiError(e) && e.forbidden
      ? <ForbiddenState>{messages.forbidden(title)}</ForbiddenState>
      : <ErrorState title={messages.errorTitle(title)} onRetry={() => { void q.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>{messages.errorBody}</ErrorState>;
  } else body = <SkeletonRows label={messages.loading(title)} />;
  return (
    <div className={wide ? 'ov-wide' : undefined}>
      <PanelErrorBoundary what={title}>
        <Panel title={title} headingLevel={2} footer={<Link to={to}>{messages.open(page)}</Link>}>{body}</Panel>
      </PanelErrorBoundary>
    </div>
  );
}

const Stat = ({ value, label, note }: { readonly value: string; readonly label: string; readonly note: string }) => (
  <>
    <p className="ov-stat">{value} <span className="sm muted">{label}</span></p>
    <p className="sm muted">{note}</p>
  </>
);

const usd = (n: number) => `$${n.toFixed(2)}`;
const chainTone: Record<OverviewAudit['chain'], Tone> = { ok: 'verified', off: 'unverified', broken: 'danger', unreadable: 'warning' };
const dash = (v: string | null) => (v === null || v === '' ? '-' : v);
const auditColumns: readonly Column<OverviewAudit['items'][number]>[] = [
  { id: 'ts', header: messages.audit.columns.time, cell: (r) => <span className="mono ov-nowrap">{r.ts === null ? messages.audit.unknownTime : formatDateTime(r.ts)}</span> },
  { id: 'actor', header: messages.audit.columns.actor, cell: (r) => <span className="mono"><UntrustedText text={dash(r.actor)} /></span> },
  { id: 'action', header: messages.audit.columns.action, cell: (r) => <span className="mono"><UntrustedText text={dash(r.action)} /></span> },
  { id: 'outcome', header: messages.audit.columns.outcome, cell: (r) => dash(r.outcome) },
];

/** Admin and superuser home. Only reads routes those roles already hold; a card for a permission the role lacks is not shown. */
export default function OverviewScreen() {
  const can = useCan();
  const has = (p: Permission) => can(p);
  const health = useHealth();
  const flows = useOverviewFlows(has('flows.read'));
  const lines = useOverviewLines(has('lines.read'));
  const agents = useOverviewAgents(has('flows.read'));
  const cost = useOverviewCost(has('cost.read'));
  const reviews = useOverviewReviews(has('reviews.read'));
  const audit = useOverviewAudit(has('audit.read'));

  const healthPill = health.data
    ? <Pill tone={health.data.ok ? 'verified' : 'danger'}>{health.data.ok ? messages.health.ok : messages.health.down}</Pill>
    : health.isError ? <Pill tone="danger">{messages.health.down}</Pill> : <span className="sm muted" role="status">{messages.health.loading}</span>;

  return (
    <div>
      <PageHeader title={messages.title} actions={healthPill}>{messages.intro}</PageHeader>
      {health.data?.devBanner === true && <p className="sm muted ov-dev">{messages.health.dev}</p>}
      <Grid min="md">
        {has('flows.read') && (
          <Card title={messages.flows.title} to="/flows" page="flows" q={flows} empty={flows.data?.items.length === 0 ? { title: messages.flows.empty, body: messages.flows.emptyBody } : null}>
            {(d) => {
              const live = d.items.filter((f) => f.active !== null).length;
              const drafts = d.items.reduce((n, f) => n + f.versions.filter((v) => v.state === 'candidate').length, 0);
              return <Stat value={String(d.items.length)} label={d.items.length === 1 ? 'flow' : 'flows'} note={messages.flows.line(live, drafts)} />;
            }}
          </Card>
        )}
        {has('lines.read') && (
          <Card title={messages.lines.title} to="/lines" page="phone numbers" q={lines} empty={lines.data?.items.length === 0 ? { title: messages.lines.empty, body: messages.lines.emptyBody } : null}>
            {(d) => <Stat value={String(d.items.length)} label={d.items.length === 1 ? 'line' : 'lines'} note={messages.lines.line(d.items.filter((l) => l.number !== null).length, d.items.filter((l) => l.testOnly).length)} />}
          </Card>
        )}
        {has('flows.read') && (
          <Card title={messages.agents.title} to="/agents" page="specialist agents" q={agents} empty={agents.data?.agents.length === 0 ? { title: messages.agents.empty, body: messages.agents.emptyBody } : null}>
            {(d) => <Stat value={String(d.agents.length)} label={d.agents.length === 1 ? 'agent' : 'agents'} note={messages.agents.line(d.tools.length)} />}
          </Card>
        )}
        {has('cost.read') && (
          <Card title={messages.cost.title} to="/cost" page="LLM cost" q={cost}>
            {(d) => (d.totalUsd === null || d.unpriced
              ? <Stat value={messages.cost.unpriced} label="" note={messages.cost.unpricedLine} />
              : <Stat value={usd(d.totalUsd)} label="USD" note={messages.cost.line} />)}
          </Card>
        )}
        {has('reviews.read') && (
          <Card title={messages.quality.title} to="/quality" page="quality" q={reviews}>
            {(d) => <Stat value={d.reviews.length >= REVIEW_CAP ? `${String(REVIEW_CAP)}+` : String(d.reviews.length)} label="to review" note={d.reviews.length === 0 ? messages.quality.none : messages.quality.line} />}
          </Card>
        )}
        {has('audit.read') && (
          <Card title={messages.audit.title} to="/audit" page="audit log" q={audit} wide empty={audit.data?.items.length === 0 ? { title: messages.audit.empty, body: messages.audit.emptyBody } : null}>
            {(d) => (
              <>
                <p><Pill tone={chainTone[d.chain]}>{messages.audit.chain[d.chain]}</Pill></p>
                <Table label={messages.audit.table} columns={auditColumns} rows={d.items} getRowId={(r) => `${r.ts}-${dash(r.action)}-${dash(r.actor)}-${String(d.items.indexOf(r))}`} />
              </>
            )}
          </Card>
        )}
      </Grid>
    </div>
  );
}
