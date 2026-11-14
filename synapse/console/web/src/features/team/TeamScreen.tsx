import { useState } from 'react';
import { isApiError } from '@/api';
import { useQueryClient } from '@tanstack/react-query';
import { isLiveStale, useLiveEvents, useLiveState } from '@/live';
import {
  EmptyState, ErrorState, ForbiddenState, PageHeader, Panel, PanelErrorBoundary, Pill, Segmented, SkeletonRows, Table, Timer,
  Link, href, formatClock, timeMs, useRouter, type Column, type Spine, type Tone,
} from '@/ui';
import type { IconName } from '@/ui';
import { messages, presenceLabel, presenceOrder } from './messages';
import { isSettled, teamKey, useTeam, type Member, type MetricWindow, type Presence, type TeamPresence } from './queries';
import { teamTestIds } from './testIds';
import './TeamScreen.css';

const tone: Record<Presence, { tone: Tone; icon: IconName }> = {
  on_call: { tone: 'human', icon: 'headset' },
  wrap_up: { tone: 'warning', icon: 'flag' },
  ready: { tone: 'verified', icon: 'check' },
  not_ready: { tone: 'unverified', icon: 'pause' },
  offline: { tone: 'unverified', icon: 'phone-off' },
};
// shortcut: Table's spine has only ai/human/locked, so Ready gets none and Wrap-up borrows locked; upgrade when ui adds accent/warning spines.
const spine: Partial<Record<Presence, Spine>> = { on_call: 'human', wrap_up: 'locked' };

const clock = (seconds: number) => `${String(Math.floor(seconds / 60))}:${String(Math.round(seconds % 60)).padStart(2, '0')}`;
const percent = (rate: number) => `${String(Math.round(rate * 100))}%`;

function PresencePill({ presence }: { readonly presence: Presence }) {
  return <Pill tone={tone[presence].tone} icon={tone[presence].icon}>{presenceLabel[presence]}</Pill>;
}

type Measure = keyof typeof messages.metrics.labels;
interface MetricDef { readonly id: Measure; readonly hour: boolean; readonly format: (w: MetricWindow) => string | null; readonly note?: (w: MetricWindow) => string | null }
const m = messages.metrics;
const metricDefs: readonly MetricDef[] = [
  { id: 'service_level', hour: true, format: (w) => (w.service_level === null ? null : percent(w.service_level)) },
  { id: 'asa_seconds', hour: true, format: (w) => (w.asa_seconds === null ? null : clock(w.asa_seconds)) },
  { id: 'handle_seconds', hour: false, format: (w) => (w.handle_seconds === null ? null : clock(w.handle_seconds)) },
  { id: 'escalation_rate', hour: false, format: (w) => (w.escalation_rate === null ? null : percent(w.escalation_rate)) },
  { id: 'containment_rate', hour: false, format: (w) => (w.containment_rate === null ? null : percent(w.containment_rate)) },
  { id: 'returned_to_ai', hour: false, format: (w) => (w.returned_to_ai === null ? null : String(w.returned_to_ai)) },
  {
    id: 'consults', hour: false,
    format: (w) => (w.consults?.count == null ? null : String(w.consults.count)),
    note: (w) => {
      const c = w.consults;
      const parts = [c?.answer_rate == null ? null : m.answered(percent(c.answer_rate)), c?.median_seconds == null ? null : m.median(clock(c.median_seconds))];
      return parts.filter((p) => p !== null).join(' · ') || null;
    },
  },
];

function Tile({ def, view, metrics }: { readonly def: MetricDef; readonly view: 'hour' | 'today'; readonly metrics: TeamPresence['metrics'] }) {
  const label = m.labels[def.id];
  const todayOnly = view === 'hour' && !def.hour;
  const source = todayOnly || view === 'today' ? metrics.today : metrics.hour;
  const value = source === null ? null : def.format(source);
  const window = view === 'hour' && def.hour ? m.hourLabel : m.todayLabel;
  const note = source === null ? null : (def.note?.(source) ?? null);
  const subline = [value === null ? m.reasons[def.id] : note, todayOnly && value !== null ? m.todayOnlyNote : window].filter((p) => p !== null).join(' · ');
  return (
    <div className="tile" data-testid={teamTestIds.tile} data-measure={def.id}>
      <div className="sm muted">{label}</div>
      {value === null ? (
        <div className="v nil" role="img" aria-label={m.noData(label)}>{messages.none}</div>
      ) : (
        <div className="v">{todayOnly ? m.todayOnly(value) : value}</div>
      )}
      <div className="sm muted">{subline}</div>
    </div>
  );
}

function Strip({ members }: { readonly members: readonly Member[] }) {
  const counts = presenceOrder.map((p) => ({ p, n: members.filter((x) => x.presence === p).length }));
  const sentence = messages.summarySentence(counts.map(({ p, n }) => `${presenceLabel[p]} ${String(n)}`));
  return (
    <>
      <p className="sr" role="status" aria-live="polite" aria-label="Team summary">{sentence}</p>
      <ul className="team-strip" aria-label={messages.summaryLabel}>
        {[...counts].sort((a, b) => presenceOrder.indexOf(a.p) - presenceOrder.indexOf(b.p)).map(({ p, n }) => (
          <li key={p} data-testid={teamTestIds.count}><b>{n}</b><PresencePill presence={p} /></li>
        ))}
      </ul>
    </>
  );
}

function Body({ data, skew, frozen }: { readonly data: TeamPresence; readonly skew: number; readonly frozen: boolean }) {
  const { navigate } = useRouter();
  const [view, setView] = useState<'hour' | 'today'>('today');
  const rows = [...data.members].sort((a, b) => presenceOrder.indexOf(a.presence) - presenceOrder.indexOf(b.presence));
  const columns: readonly Column<Member>[] = [
    { id: 'name', header: messages.agents.columns.name, cell: (a) => <b>{a.name}</b> },
    { id: 'state', header: messages.agents.columns.state, cell: (a) => <PresencePill presence={a.presence} /> },
    {
      id: 'since', header: messages.agents.columns.since, align: 'end',
      cell: (a) => {
        const since = timeMs(a.since);
        return since === null ? messages.none : <span aria-hidden="true"><Timer since={since} now={() => Date.now() + skew} frozen={frozen} /></span>;
      },
    },
    {
      id: 'call', header: messages.agents.columns.call,
      cell: (a) => a.callId === null ? <span className="muted">{messages.none}</span> : (
        <Link to={href('/wall/:cid', { cid: a.callId })} tabIndex={-1} aria-label={messages.agents.openCallFor(a.name)}>{messages.agents.openCall}</Link>
      ),
    },
  ];
  const queueColumns: readonly Column<TeamPresence['queues'][number]>[] = [
    { id: 'queue', header: messages.queues.columns.queue, cell: (q) => <b>{q.name}</b> },
    { id: 'waiting', header: messages.queues.columns.waiting, cell: (q) => String(q.waiting) },
    { id: 'target', header: messages.queues.columns.target, cell: (q) => messages.queues.target(clock(q.target_seconds)) },
    {
      id: 'oldest', header: messages.queues.columns.oldest,
      cell: (q) => q.oldest_wait_seconds === null ? <span className="muted">{messages.queues.nobody}</span> : (
        <span className="row g2">
          <span className="mono">{clock(q.oldest_wait_seconds)}</span>
          {q.oldest_wait_seconds > q.target_seconds
            ? <Pill tone="warning">{messages.queues.over}</Pill>
            : <Pill tone="ai" icon="check">{messages.queues.within}</Pill>}
        </span>
      ),
    },
  ];
  return (
    <>
      <Strip members={data.members} />
      <PanelErrorBoundary what="the agents">
        <Panel title={messages.agents.title} headingLevel={2} body="flat" footer={<span className="xs muted">{messages.agents.hint}</span>}>
          <Table
            label={messages.agents.table} columns={columns} rows={rows} getRowId={(a) => a.id}
            rowAttrs={(a) => ({ 'data-testid': teamTestIds.agent, 'data-name': a.name })}
            spine={(a) => spine[a.presence]}
            onActivate={(a) => { if (a.callId !== null) navigate(href('/wall/:cid', { cid: a.callId })); }}
            empty={<EmptyState title={messages.agents.empty.title}>{messages.agents.empty.body}</EmptyState>}
          />
        </Panel>
      </PanelErrorBoundary>
      <PanelErrorBoundary what="the queues">
        <Panel title={messages.queues.title} headingLevel={2} body="flat">
          <Table
            label={messages.queues.table} columns={queueColumns} rows={data.queues} getRowId={(q) => q.id}
            rowAttrs={() => ({ 'data-testid': teamTestIds.queue })}
            empty={<EmptyState title={messages.queues.empty.title}>{messages.queues.empty.body}</EmptyState>}
          />
        </Panel>
      </PanelErrorBoundary>
      <PanelErrorBoundary what="the metrics">
        <Panel
          title={m.title} headingLevel={2}
          actions={<Segmented label={m.window} value={view} options={[{ value: 'hour', label: m.hour }, { value: 'today', label: m.today }]} onChange={setView} />}
        >
          <div className="tiles">{metricDefs.map((def) => <Tile key={def.id} def={def} view={view} metrics={data.metrics} />)}</div>
        </Panel>
      </PanelErrorBoundary>
    </>
  );
}

export default function TeamScreen() {
  const query = useTeam();
  const live = useLiveState();
  const client = useQueryClient();
  // Between polls the stream moves a state or a count. The poll stays the truth: it replaces whatever the stream wrote.
  useLiveEvents((event) => {
    if (event.type === 'presence') {
      client.setQueryData<TeamPresence>(teamKey, (old) => old && {
        ...old,
        members: old.members.map((m) => (m.id === event.userId && m.presence !== event.presence
          ? { ...m, presence: event.presence, since: new Date().toISOString(), callId: event.presence === 'on_call' ? m.callId : null }
          : m)),
      });
    } else if (event.type === 'queue.counts') {
      client.setQueryData<TeamPresence>(teamKey, (old) => old && {
        ...old,
        queues: old.queues.map((q) => (q.id === event.queue ? { ...q, waiting: event.waiting, oldest_wait_seconds: event.waiting === 0 ? null : q.oldest_wait_seconds } : q)),
      });
    }
  });
  const error = query.error;
  const failing = query.isError;
  const dimmed = (failing && query.data !== undefined) || isLiveStale(live.status);
  const fresh = query.dataUpdatedAt > 0 ? query.dataUpdatedAt : undefined;
  const skew = query.data === undefined ? 0 : (timeMs(query.data.serverTime) ?? query.dataUpdatedAt) - query.dataUpdatedAt;
  const subtitle = fresh === undefined ? undefined : (dimmed ? messages.lastFresh : messages.updated)(formatClock(fresh));

  let content;
  if (isApiError(error) && error.forbidden) content = <ForbiddenState>{messages.forbidden}</ForbiddenState>;
  else if (isSettled(error)) content = <EmptyState title={messages.notWired.title}>{messages.notWired.body}</EmptyState>;
  else if (query.data === undefined && failing) {
    content = (
      <ErrorState title={messages.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(error) ? error.ref : undefined}>
        {messages.error.body}
      </ErrorState>
    );
  } else if (query.data === undefined) content = <SkeletonRows label={messages.loading} rows={6} />;
  else {
    content = (
      <>
        {failing && (
          <ErrorState title={messages.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(error) ? error.ref : undefined}>
            {messages.errorStale(formatClock(fresh ?? 0))}
          </ErrorState>
        )}
        <div className={dimmed ? 'team-dim' : undefined}><Body data={query.data} skew={skew} frozen={dimmed} /></div>
      </>
    );
  }

  return (
    <div className="team">
      <PageHeader title={messages.title} actions={failing && query.data !== undefined ? <span data-testid={teamTestIds.stale}><Pill tone="warning">{messages.stale}</Pill></span> : undefined}>
        {subtitle}
      </PageHeader>
      {content}
    </div>
  );
}
