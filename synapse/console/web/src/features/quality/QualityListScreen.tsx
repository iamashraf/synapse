import { useState } from 'react';
import { Banner, Button, DroppedNote, EmptyState, formatClock, formatDateTime, Icon, PageHeader, Pill, Segmented, SkeletonRows, Table, UntrustedText, href, useRouter, type Column } from '@/ui';
import { itemKeys, messages as m } from './messages';
import { Problem } from './Problem';
import { useReviewList, type ListState, type ReviewRow } from './queries';
import './quality.css';

const states: readonly ListState[] = ['unreviewed', 'reviewed', 'all'];
const fromUrl = (): ListState => states.find((s) => s === new URLSearchParams(window.location.search).get('state')) ?? 'unreviewed';

/** Flagged first, then newest. Applied when the list loads or the user asks, never on a refetch. */
const order = (rows: readonly ReviewRow[]): ReviewRow[] =>
  [...rows].sort((a, b) => Number(b.verdict === 'flagged') - Number(a.verdict === 'flagged') || Date.parse(b.ended_at) - Date.parse(a.ended_at));

const ended = (iso: string) => (new Date(iso).toDateString() === new Date().toDateString() ? formatClock(iso).slice(0, 5) : formatDateTime(iso));

const columns: readonly Column<ReviewRow>[] = [
  { id: 'caller', header: m.list.columns.caller, nowrap: true, cell: (r) => <span className="mono"><UntrustedText text={r.caller_label} /></span> },
  { id: 'line', header: m.list.columns.line, nowrap: true, cell: (r) => <UntrustedText text={r.line} /> },
  { id: 'ended', header: m.list.columns.ended, nowrap: true, cell: (r) => <span className="mono">{ended(r.ended_at)}</span> },
  {
    id: 'verdict',
    header: m.list.columns.verdict,
    cell: (r) => (
      <span className="row q-pills">
        {r.verdict === 'flagged' ? <Pill tone="warning">{m.list.flagged}</Pill> : <Pill tone="verified">{m.list.ok}</Pill>}
        {itemKeys.filter((k) => r.flags.includes(k)).map((k) => <Pill key={k} tone="unverified" icon="flag">{m.flags[k]}</Pill>)}
      </span>
    ),
  },
  {
    id: 'review',
    header: m.list.columns.review,
    cell: (r) => (r.review_state === 'reviewed' ? <Pill tone="human" icon="check">{r.reviewed_by === null ? m.list.reviewed : m.list.reviewedBy(r.reviewed_by)}</Pill> : <Pill tone="unverified" icon="clock">{m.list.unreviewed}</Pill>),
  },
];

export default function QualityListScreen() {
  const { navigate } = useRouter();
  const [state, setState] = useState<ListState>(fromUrl);
  const query = useReviewList(state);
  // The rows on screen. A refetch updates them in place but never reorders or adds: new calls wait behind the banner.
  const [snap, setSnap] = useState<{ readonly state: ListState; readonly rows: readonly ReviewRow[] } | null>(null);
  const latest = query.data?.reviews;
  if (latest && snap?.state !== state) setSnap({ state, rows: order(latest) });

  const fresh = latest ? new Map(latest.map((r) => [r.call_id, r])) : new Map<string, ReviewRow>();
  const shown = snap?.state === state ? snap.rows.map((r) => fresh.get(r.call_id) ?? r) : [];
  const held = latest && snap ? latest.filter((r) => !snap.rows.some((s) => s.call_id === r.call_id)).length : 0;

  const pick = (next: ListState) => {
    window.history.replaceState(null, '', `/quality?state=${next}`);
    setState(next);
  };

  return (
    <div className="q">
      <PageHeader title={m.list.title}>{m.list.note}</PageHeader>
      <div className="row q-bar">
        <Segmented label={m.list.filterLabel} value={state} options={states.map((s) => ({ value: s, label: m.list.filters[s] }))} onChange={pick} />
        {snap?.state === state && <span className="sm">{m.list.count(shown.length)}</span>}
        <span className="sm muted"><Icon name="info" size="sm" /> {m.list.audit}</span>
      </div>
      {held > 0 && (
        <Banner tone="ai" title={m.list.newCalls(held)} action={<Button size="sm" onClick={() => { if (latest) setSnap({ state, rows: order(latest) }); }}>{m.list.show}</Button>} />
      )}
      {query.isError && <Problem error={query.error} onRetry={() => { void query.refetch(); }} />}
      {snap?.state === state ? (
        <Table
          label={m.list.tableLabel}
          columns={columns}
          rows={shown}
          getRowId={(r) => r.call_id}
          rowAttrs={(r) => ({ 'data-verdict': r.verdict })}
          onActivate={(r) => { navigate(href('/quality/:cid', { cid: r.call_id })); }}
          empty={<EmptyState title={m.list.empty[state].title}>{m.list.empty[state].body}</EmptyState>}
        />
      ) : query.isError ? null : (
        <SkeletonRows label={m.list.loading} />
      )}
      <DroppedNote count={query.data?.dropped} />
    </div>
  );
}
