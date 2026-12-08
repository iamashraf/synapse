import { agentLabel, EmptyState, formatDateTime, Icon, PageHeader, Panel, Pill, SkeletonRows, Table, UntrustedText, useParams, useRouter, type Column } from '@/ui';
import { useCan } from '@/auth';
import { checkKeys, messages as m } from './messages';
import { CachePill, Outcome, ReviewPill, score } from './outcome';
import { Problem } from './Problem';
import { ReviewPanel } from './ReviewPanel';
import { useAnswer, type AnswerDetail } from './queries';
import './answers.css';

type Passage = AnswerDetail['passages'][number];

function Detail({ a }: { readonly a: AnswerDetail }) {
  const can = useCan();
  const columns: readonly Column<Passage>[] = [
    { id: 'n', header: m.detail.columns.n, cell: (p) => <span className="mono">{p.n}</span> },
    { id: 'document', header: m.detail.columns.document, cell: (p) => <UntrustedText text={p.document} /> },
    { id: 'passage', header: m.detail.columns.passage, cell: (p) => <span className="mono"><UntrustedText text={p.passage_id} /></span> },
    { id: 'tags', header: m.detail.columns.tags, cell: (p) => <span className="row an-pills">{(p.tags ?? []).map((t) => <Pill key={t} tone="unverified"><UntrustedText text={t} /></Pill>)}</span> },
    { id: 'cited', header: m.detail.columns.cited, cell: (p) => (a.cited.includes(p.passage_id) ? <Pill tone="verified" icon="check">{m.detail.citedPill}</Pill> : null) },
  ];
  return (
    <div className="an-cols">
      <div className="an-aside">
        <Panel title={m.detail.question} actions={<Pill tone="warning">{m.detail.untrusted}</Pill>}><p><UntrustedText text={a.question} /></p></Panel>
        <Panel title={m.detail.spoken} actions={<Pill tone="warning">{m.detail.untrusted}</Pill>}><p><UntrustedText text={a.spoken} /></p></Panel>
        <Panel title={m.detail.failures}>
          {a.failures.length === 0 ? <span className="sm muted">{m.detail.noFailures}</span> : <ul className="an-list">{a.failures.map((f, i) => <li key={`${f}-${String(i)}`}><UntrustedText text={f} /></li>)}</ul>}
        </Panel>
      </div>
      <div className="an-aside">
        {can('answer.review') && <ReviewPanel a={a} />}
        <Panel title={m.detail.checks}>
          <div className="row an-pills">
            {checkKeys.map((k) => {
              const r = a.checks[k];
              return <Pill key={k} tone={r === 'pass' ? 'verified' : r === 'fail' ? 'danger' : 'unverified'}>{m.detail.checkNames[k]}: {m.detail.results[r]}</Pill>;
            })}
          </div>
        </Panel>
        <Panel title={m.detail.passages} body="flat">
          <div className="an-scroll">
            <Table label={m.detail.passages} columns={columns} rows={a.passages} getRowId={(p) => p.passage_id} empty={<EmptyState title={m.detail.noPassages} />} />
          </div>
        </Panel>
        <Panel title={m.detail.ids}>
          <dl className="an-kv">
            <dt>{m.detail.call}</dt><dd className="mono"><UntrustedText text={a.call_id} /></dd>
            <dt>{m.detail.trace}</dt><dd className="mono">{a.trace_id === null ? m.detail.noTrace : <UntrustedText text={a.trace_id} />}</dd>
            <dt>{m.detail.agent}</dt><dd>{a.agent === null ? m.outcome.none : <UntrustedText text={agentLabel(a.agent)} />}</dd>
          </dl>
        </Panel>
      </div>
    </div>
  );
}

export default function AnswerDetailScreen() {
  const { aid } = useParams('/knowledge/answers/:aid');
  const { navigate } = useRouter();
  const query = useAnswer(aid);
  const a = query.data;
  const back = <a href="/knowledge/answers" onClick={(event) => { event.preventDefault(); navigate('/knowledge/answers'); }}>{m.detail.back}</a>;
  return (
    <div className="an">
      {a ? (
        <PageHeader
          back={back}
          title={m.list.title}
          status={(
            <>
              <Outcome status={a.status} />
              <CachePill cache={a.cache} />
              <ReviewPill review={a.review} />
              <span className="sm mono">{m.list.columns.score} {score(a.gate_score)}</span>
              {a.created_at !== null && <span className="sm mono">{formatDateTime(a.created_at)}</span>}
              <Pill tone="locked" icon="eye">{m.detail.audited}</Pill>
            </>
          )}
        />
      ) : !query.isError && back}
      {a && <p className="sm"><Icon name="info" size="sm" /> {m.detail.auditNotice}</p>}
      {a ? <Detail a={a} /> : query.isError ? (
        <Problem error={query.error} onRetry={() => { void query.refetch(); }} missing={<EmptyState title={m.detail.notFound.title} action={back}>{m.detail.notFound.body}</EmptyState>} />
      ) : <SkeletonRows label={m.detail.loading} />}
    </div>
  );
}
