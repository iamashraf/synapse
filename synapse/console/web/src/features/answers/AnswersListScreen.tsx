import { useState } from 'react';
import { DroppedNote, EmptyState, formatClock, formatDateTime, href, Icon, PageHeader, Segmented, SkeletonRows, Table, UntrustedText, useRouter, type Column } from '@/ui';
import { messages as m } from './messages';
import { CachePill, isRefused, Outcome, ReviewPill, score } from './outcome';
import { Problem } from './Problem';
import { useAnswerList, type AnswerRow, type ListFilter } from './queries';
import './answers.css';

const filters: readonly ListFilter[] = ['review', 'all'];
const when = (iso: string | null) => (iso === null ? '' : new Date(iso).toDateString() === new Date().toDateString() ? formatClock(iso).slice(0, 5) : formatDateTime(iso));

const columns: readonly Column<AnswerRow>[] = [
  { id: 'time', header: m.list.columns.time, nowrap: true, cell: (r) => <span className="mono">{when(r.created_at)}</span> },
  { id: 'question', header: m.list.columns.question, cell: (r) => <span className="tbl-prose"><UntrustedText text={r.question} /></span> },
  { id: 'outcome', header: m.list.columns.outcome, cell: (r) => <Outcome status={r.status} /> },
  { id: 'cache', header: m.list.columns.cache, nowrap: true, cell: (r) => <CachePill cache={r.cache} /> },
  { id: 'score', header: m.list.columns.score, cell: (r) => <span className="mono">{score(r.gate_score)}</span> },
  { id: 'cited', header: m.list.columns.cited, cell: (r) => <span className="mono">{r.cited.length}</span> },
  { id: 'review', header: m.list.columns.review, cell: (r) => <ReviewPill review={r.review} /> },
];

export default function AnswersListScreen() {
  const { navigate } = useRouter();
  const [filter, setFilter] = useState<ListFilter>('review');
  const query = useAnswerList(filter);
  const rows = query.data?.answers;
  return (
    <div className="an">
      <PageHeader title={m.list.title}>{m.list.note}</PageHeader>
      <div className="row an-bar">
        <Segmented label={m.list.filterLabel} value={filter} options={filters.map((f) => ({ value: f, label: m.list.filters[f] }))} onChange={setFilter} />
        {rows && <span className="sm">{m.list.count(rows.length)}</span>}
        <span className="sm muted"><Icon name="info" size="sm" /> {m.detail.auditNotice}</span>
      </div>
      {query.isError && <Problem error={query.error} onRetry={() => { void query.refetch(); }} />}
      {rows ? (
        <div className="an-scroll">
          <Table
            label={m.list.tableLabel}
            columns={columns}
            rows={rows}
            getRowId={(r) => r.answer_id}
            rowAttrs={(r) => ({ 'data-outcome': isRefused(r.status) ? 'refused' : 'other' })}
            onActivate={(r) => { navigate(href('/knowledge/answers/:aid', { aid: r.answer_id })); }}
            empty={<EmptyState title={m.list.empty[filter].title}>{m.list.empty[filter].body}</EmptyState>}
          />
          <DroppedNote count={query.data?.dropped} />
        </div>
      ) : query.isError ? null : (
        <SkeletonRows label={m.list.loading} />
      )}
    </div>
  );
}
