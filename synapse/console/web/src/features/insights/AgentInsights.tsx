import { isApiError } from '@/api';
import { useCan } from '@/auth';
import { agentLabel, DroppedNote, EmptyState, ErrorState, ForbiddenState, Link, Pill, SkeletonRows, UntrustedText, formatVersion, href } from '@/ui';
import { messages } from './messages';
import { useMisses, usePromptDetail, type Misses, type PromptDetail } from './queries';
import './insights.css';

const m = messages;
const topic = m.topic;
type Detail = PromptDetail;

/** Counts, reasons and topics of the last days' misses, with the one next step. Question text appears only when the server sent it (answer.read). */
export function MissesBody({ data }: { readonly data: Misses }) {
  const can = useCan();
  if (data.total === 0) return <p className="muted sm">{m.misses.none(data.days)}</p>;
  const tags = Object.entries(data.byTag);
  const docsLink = (tag: string | undefined) => (tag === undefined ? '/knowledge/documents' : `/knowledge/documents?tag=${encodeURIComponent(tag)}`);
  const asked = data.rows.filter((r) => r.question !== null);
  return (
    <div className="ins-stack">
      <p className="sm">{m.misses.total(data.total)}. <span className="muted">{m.misses.note(data.days)}</span></p>
      <h5>{m.misses.reasons}</h5>
      <ul className="ins-list" aria-label={m.misses.reasons}>
        {Object.entries(data.byReason).map(([k, c]) => <li key={k}><span>{m.misses.reason(k)}</span> <span className="num">{c}</span></li>)}
      </ul>
      <h5>{m.misses.topics}</h5>
      {tags.length === 0
        ? <p className="muted sm">{m.misses.noTopic}</p>
        : (
          <ul className="ins-list" aria-label={m.misses.topics}>
            {tags.map(([t, c]) => (
              <li key={t}>
                <span>{topic(t)}</span> <span className="num">{c}</span>
                {can('document.read') && <Link to={docsLink(t)} aria-label={m.misses.addDocumentTopic(topic(t))}>{m.misses.addDocument}</Link>}
              </li>
            ))}
          </ul>
        )}
      {asked.length > 0 && (
        <>
          <h5>{m.misses.questions}</h5>
          <ul className="ins-list" aria-label={m.misses.questions}>
            {asked.map((r) => (
              <li key={r.answerId}>
                <span><UntrustedText text={r.question ?? ''} />{r.repeats > 1 && <span className="muted"> ({m.misses.asked(r.repeats)})</span>}<span className="muted xs"> {m.misses.reason(r.reason)}{r.sub !== null && `: ${m.misses.sub(r.sub)}`}</span></span>
                {can('answer.read') && <Link to={`/knowledge/answers/${r.answerId}`}>{m.misses.openAnswer}</Link>}
              </li>
            ))}
          </ul>
        </>
      )}
      <DroppedNote count={data.dropped} />
      {can('document.read') && tags.length === 0 && <Link to={docsLink(undefined)}>{m.misses.addDocument}</Link>}
    </div>
  );
}

function Counts({ d }: { readonly d: Detail }) {
  const v = d.versions.find((x) => x.version === d.running);
  const c = m.calls;
  if (d.evidence !== 'ok') return <p className="muted sm">{d.evidence === 'off' ? c.off : c.unavailable}</p>;
  if (v === undefined || d.running === null) return <p className="muted sm">{c.noRunning}</p>;
  const e = v.evidence;
  return (
    <>
      <p className="sm muted">{c.running(formatVersion(d.running))}</p>
      {e === null
        ? <p className="muted sm">{c.noCalls}</p>
        : (
          <dl className="flows-inspector-kv">
            <dt>{c.rows.calls}</dt><dd className="num">{e.calls ?? '-'}</dd>
            <dt>{c.rows.refused}</dt><dd className="num">{e.refused ?? '-'}</dd>
            <dt>{c.rows.handoffs}</dt><dd className="num">{e.handoffs ?? '-'}</dd>
            <dt>{c.rows.guardFlags}</dt><dd className="num">{e.guardFlags ?? '-'}</dd>
            <dt>{c.rows.toPerson}</dt><dd className="num">{e.toPerson ?? '-'}</dd>
          </dl>
        )}
      <p className="xs muted">{c.note}</p>
      <h5>{m.scorecard.title}</h5>
      {e === null || e.scorecard.scoredCalls === 0
        ? <p className="muted sm">{m.scorecard.none}</p>
        : (
          <>
            <p className="ins-chips">
              <Pill tone="verified">{m.scorecard.yes} {e.scorecard.items.yes}</Pill>
              <Pill tone="warning">{m.scorecard.partly} {e.scorecard.items.partly}</Pill>
              <Pill tone="danger">{m.scorecard.no} {e.scorecard.items.no}</Pill>
            </p>
            <p className="xs muted">{m.scorecard.line(e.scorecard.scoredCalls)}</p>
          </>
        )}
    </>
  );
}

/** Feedback on the running version and new versions waiting: from the registry and the console's own store, so it shows without call-state. */
function PromptLine({ d }: { readonly d: Detail }) {
  const fb = d.versions.find((x) => x.version === d.running)?.feedback ?? [];
  const waiting = d.versions.filter((x) => x.state === 'candidate').length;
  return (
    <>
      <h5>{m.prompt.title}</h5>
      <p className="sm">
        {fb.length === 0 && waiting === 0 ? m.prompt.nothing : m.prompt.feedback(fb.length, fb.filter((f) => f.improve).length)}
        {waiting > 0 && <> {m.prompt.candidates(waiting)}.</>}
      </p>
    </>
  );
}

/** The "Results" tab for one agent step. Read only: every action is a link to the screen that already gates it. */
export function AgentInsights({ agent }: { readonly agent: string }) {
  const can = useCan();
  const detail = usePromptDetail(agent, can('prompts.read'));
  // The server's agent filter takes a registry-style name; a step that names another kind (a hyphen) has no miss read.
  const fits = /^[a-z][a-z0-9_]{0,39}$/.test(agent);
  const misses = useMisses(agent, can('insights.read') && fits);
  const err = detail.error;
  let top;
  if (detail.data) {
    top = (
      <>
        <h4>{m.calls.title}</h4>
        <Counts d={detail.data} />
        <PromptLine d={detail.data} />
        <p><Link to={href('/prompts/:agent', { agent })}>{m.prompt.open}</Link></p>
      </>
    );
  } else if (!can('prompts.read') || (isApiError(err) && err.forbidden)) top = <ForbiddenState>{m.forbidden}</ForbiddenState>;
  else if (isApiError(err) && err.status === 404) top = <EmptyState title={m.unknownAgent(agentLabel(agent))} />;
  else if (detail.isError) top = <ErrorState title={m.errorTitle} onRetry={() => { void detail.refetch(); }} reference={isApiError(err) ? err.ref : undefined}>{m.errorBody}</ErrorState>;
  else top = <SkeletonRows label={m.loading} />;

  let low = null;
  if (can('insights.read') && fits) {
    const e = misses.error;
    let body;
    if (misses.data) body = <MissesBody data={misses.data} />;
    else if (isApiError(e) && e.forbidden) body = <ForbiddenState>{m.misses.forbidden}</ForbiddenState>;
    else if (misses.isError) body = <ErrorState title={m.misses.errorTitle} onRetry={() => { void misses.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>{m.errorBody}</ErrorState>;
    else body = <SkeletonRows label={m.loading} />;
    low = <><h4>{m.misses.title}</h4>{body}</>;
  }
  return (
    <div className="ins-stack">
      {top}
      {low}
      {can('flows.draft') && <><h4>{m.change.title}</h4><p className="sm">{m.change.body} <Link to="/agents">{m.change.open}</Link></p></>}
    </div>
  );
}
