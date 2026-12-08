import { useState, type ReactNode } from 'react';
import { isApiError } from '@/api';
import { agentLabel, DroppedNote, EmptyState, ErrorState, ForbiddenState, Link, PageHeader, Panel, Pill, Segmented, Skeleton, SkeletonRows, StatTile, Table, formatDateTime, formatUsd, formatVersion, href, type Column } from '@/ui';
import { byVersion, summarise, type Summary, type VersionRow } from './aggregate';
import { messages } from './messages';
import { PERIODS, useFleetHealth, type FleetHealth, type Period, type WorstTurn } from './queries';
import { Sparkline } from './Sparkline';
import './HealthScreen.css';

const SCALE_S = 10;
const n = new Intl.NumberFormat('en');
/** Whole cents when the figure is whole cents, else four decimals so a small cost is not rounded away. */
const seconds = (v: number | null) => (v === null ? '-' : v.toFixed(1));
const percent = (v: number | null) => (v === null ? '-' : String(Math.round(v * 100)));
const options = PERIODS.map((d) => ({ value: String(d), label: messages.periodLabel(d) }));

const Version = ({ agent, version }: { readonly agent: string | null; readonly version: string | null }) =>
  agent === null ? <span className="muted">{messages.versions.noAgent}</span> : <><span className="mono hl-agent" title={agent}>{agentLabel(agent)}</span>{version !== null && <span className="mono muted"> {formatVersion(version)}</span>}</>;

interface Stat { readonly value: string; readonly note: ReactNode; readonly nil?: string }

/** One note per stat for a source that is off or down: no number, never a made-up zero. */
function stats(d: FleetHealth, s: Summary): Record<'calls' | 'spend' | 'firstAudio' | 'deadlines', Stat> {
  const { evidence: e, budgetUsd } = d;
  const calls: Stat = e.calls === 'ok'
    ? { value: n.format(s.calls), note: messages.stats.window(d.days) }
    : { value: '-', note: e.calls === 'off' ? messages.evidence.callsOff : messages.evidence.callsDown, nil: messages.stats.calls };
  const budget = formatUsd(budgetUsd);
  const spend: Stat = e.cost !== 'ok'
    ? { value: '-', note: e.cost === 'off' ? messages.evidence.costOff : messages.evidence.costDown, nil: messages.stats.spend }
    : s.spendUsd === null
      ? { value: '-', note: messages.stats.noCost, nil: messages.stats.spend }
      : {
          value: formatUsd(s.spendUsd),
          note: s.breaches > 0
            ? <><Pill tone="warning">{messages.stats.overBudget(s.breaches, budget)}</Pill><Link to="/cost">{messages.stats.byDay}</Link></>
            : s.spendPartial ? messages.stats.partial : messages.stats.underBudget(budget),
        };
  const firstAudio: Stat = e.calls !== 'ok' || s.p95 === null
    ? { value: '-', note: e.calls === 'ok' ? messages.stats.noTurns : calls.note, nil: messages.stats.firstAudio }
    : { value: seconds(s.p95), note: messages.stats.slowest };
  const deadlines: Stat = s.deadlineCalls === null
    ? { value: '-', note: e.deadlines === 'off' ? messages.evidence.deadlinesOff : messages.evidence.deadlinesDown, nil: messages.stats.deadlines }
    : { value: n.format(s.deadlineCalls), note: messages.stats.deadlineShare(`${s.calls === 0 ? '0' : String(Math.round((s.deadlineCalls / s.calls) * 100))}%`) };
  return { calls, spend, firstAudio, deadlines };
}

function SummaryStats({ d }: { readonly d: FleetHealth }) {
  const s = stats(d, summarise(d));
  const tile = (label: string, v: Stat, unit?: string) => (
    <StatTile label={label} value={<>{v.value}{unit !== undefined && v.nil === undefined && <span className="hl-unit"> {unit}</span>}</>} change={<span className="hl-note">{v.note}</span>} {...(v.nil !== undefined ? { nilLabel: messages.stats.unavailable(v.nil) } : {})} />
  );
  return (
    <div className="hl-stats" role="group" aria-label={messages.summary}>
      {tile(messages.stats.calls, s.calls)}
      {tile(messages.stats.spend, s.spend)}
      {tile(messages.stats.firstAudio, s.firstAudio, messages.stats.seconds)}
      {tile(messages.stats.deadlines, s.deadlines)}
    </div>
  );
}

const versionColumns: readonly Column<VersionRow>[] = [
  { id: 'agent', header: messages.versions.columns.agent, nowrap: true, cell: (r) => <Version agent={r.agent} version={r.version} /> },
  { id: 'calls', header: messages.versions.columns.calls, align: 'end', cell: (r) => n.format(r.calls) },
  {
    id: 'cost', header: messages.versions.columns.cost, align: 'end',
    cell: (r) => (
      <span className="hl-cost">
        {r.breaches > 0 && <Pill tone="warning">{messages.versions.overBudget(r.breaches)}</Pill>}
        {r.costUsd === null ? <span title={messages.versions.unpricedReason}>-</span> : formatUsd(r.costUsd)}
      </span>
    ),
  },
  { id: 'fa', header: messages.versions.columns.firstAudio, align: 'end', cell: (r) => `${seconds(r.p50)} / ${seconds(r.p95)}` },
  { id: 'refusal', header: messages.versions.columns.refusal, align: 'end', cell: (r) => percent(r.refusal) },
  { id: 'guard', header: messages.versions.columns.guard, align: 'end', cell: (r) => percent(r.guard) },
  { id: 'deadline', header: messages.versions.columns.deadline, align: 'end', cell: (r) => percent(r.deadline) },
  { id: 'handoff', header: messages.versions.columns.handoff, align: 'end', cell: (r) => percent(r.handoff) },
  {
    id: 'trend', header: messages.versions.columns.trend,
    cell: (r) => {
      const last = r.trend.findLast((v) => v !== null) ?? null;
      return last === null ? <span className="muted">-</span> : <Sparkline values={r.trend} scale={SCALE_S} label={messages.versions.spark(seconds(last), SCALE_S)} />;
    },
  },
];

const worstColumns: readonly Column<WorstTurn>[] = [
  {
    id: 'call', header: messages.worst.columns.call,
    cell: (r) => <Link to={href('/wall/:cid', { cid: r.callId })} aria-label={messages.worst.open(r.callId, r.seq)} className="mono">{r.callId}</Link>,
  },
  { id: 'turn', header: messages.worst.columns.turn, align: 'end', cell: (r) => String(r.seq) },
  { id: 'when', header: messages.worst.columns.when, cell: (r) => <span className="hl-nowrap">{formatDateTime(r.at)}</span> },
  { id: 'agent', header: messages.worst.columns.agent, cell: (r) => <Version agent={r.agent} version={r.version} /> },
  { id: 'fa', header: messages.worst.columns.firstAudio, align: 'end', cell: (r) => seconds(r.firstAudio) },
];

function Loaded({ d }: { readonly d: FleetHealth }) {
  if (d.rows.length === 0 && d.worstTurns.length === 0 && d.worstTurnsDropped === 0) {
    return <Panel title={messages.versions.title} headingLevel={2}><EmptyState title={messages.empty.title}>{messages.empty.body}</EmptyState></Panel>;
  }
  return (
    <>
      <SummaryStats d={d} />
      <Panel title={messages.versions.title} headingLevel={2} body="flat" actions={<span className="sm muted">{messages.versions.hint}</span>}>
        <div className="hl-versions"><Table label={messages.versions.table} columns={versionColumns} rows={byVersion(d.rows)} getRowId={(r) => r.key} stickyFirstColumn /></div>
      </Panel>
      <Panel title={messages.worst.title} headingLevel={2} body="flat" actions={<span className="sm muted">{messages.worst.hint}</span>}>
        <Table label={messages.worst.table} columns={worstColumns} rows={d.worstTurns} getRowId={(r) => `${r.callId}-${String(r.seq)}`} empty={<p className="sm muted hl-pad">{messages.worst.empty}</p>} />
        <DroppedNote count={d.worstTurnsDropped} />
      </Panel>
    </>
  );
}

function Loading() {
  return (
    <div className="col g4">
      <div className="hl-stats" aria-hidden="true">{[0, 1, 2, 3].map((i) => <div key={i} className="stat"><Skeleton /></div>)}</div>
      <Panel title={messages.versions.title} headingLevel={2}><SkeletonRows label={messages.loading} /></Panel>
      <Panel title={messages.worst.title} headingLevel={2}><SkeletonRows label={messages.loading} /></Panel>
    </div>
  );
}

/** Supervisor page: how each agent and prompt version did over a period. Every figure comes from GET /api/health/fleet. */
export default function HealthScreen() {
  const [days, setDays] = useState<Period>(7);
  const q = useFleetHealth(days);
  const e = q.error;
  let body: ReactNode;
  if (q.data) body = <Loaded d={q.data} />;
  else if (q.isError) {
    body = isApiError(e) && e.forbidden
      ? <ForbiddenState>{messages.forbidden}</ForbiddenState>
      : (
        <ErrorState title={messages.errorTitle} onRetry={() => { void q.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>
          {isApiError(e) && e.code === 'not_configured' ? messages.notConfigured : messages.errorBody}
        </ErrorState>
      );
  } else body = <Loading />;
  return (
    <div className="col g4 hl">
      <PageHeader title={messages.title} actions={<Segmented label={messages.period} value={String(days)} options={options} onChange={(v) => { setDays(Number(v) as Period); }} />}>
        {messages.lede}
      </PageHeader>
      {body}
    </div>
  );
}
