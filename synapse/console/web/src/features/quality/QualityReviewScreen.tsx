import { useRef, useState, type KeyboardEvent } from 'react';
import { isApiError } from '@/api';
import {
  Banner, Button, ConfirmDialog, EmptyState, ExternalLink, formatClock, formatDateTime, formatDuration, formatDurationWords, Icon, PageHeader, Panel, Pill,
  SkeletonRows, Transcript, UntrustedText, useParams, useRouter, useToast, type Tone,
} from '@/ui';
import { itemKeys, messages as m, type ItemKey } from './messages';
import { Problem } from './Problem';
import { useReview, useScore, type Result, type Review } from './queries';
import './quality.css';

const MAX_COMMENT = 500;
type Draft = Record<ItemKey, { score: Result | null; comment: string }>;
const resultTone: Record<Result, Tone> = { yes: 'verified', partly: 'warning', no: 'danger' };
const fromCard = (card: Review['scorecard']): Draft =>
  Object.fromEntries(itemKeys.map((k) => { const c = card.find((x) => x.item === k); return [k, { score: c?.score ?? null, comment: c?.comment ?? '' }]; })) as Draft;
const mmss = (seconds: number) => <span className="mono">{formatDuration(seconds)}</span>;
const hhmm = (iso: string) => formatClock(iso).slice(0, 5);

function ResultPill({ result }: { readonly result: Result | null }) {
  return result === null ? <Pill tone="unverified" icon="minus">Not scored</Pill> : <Pill tone={resultTone[result]}>{m.results[result]}</Pill>;
}

function ScoreRadio({ labelId, value, onChange }: { readonly labelId: string; readonly value: Result | null; readonly onChange: (next: Result) => void }) {
  const options: readonly Result[] = ['yes', 'partly', 'no'];
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = event.key === 'ArrowRight' || event.key === 'ArrowDown' ? 1 : event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1 : 0;
    if (step === 0) return;
    event.preventDefault();
    const at = options.indexOf(value ?? 'yes');
    const next = options[(at + step + options.length) % options.length] ?? 'yes';
    onChange(next);
    event.currentTarget.querySelectorAll<HTMLElement>('[role=radio]')[options.indexOf(next)]?.focus();
  };
  return (
    <div className="seg q-radios" role="radiogroup" aria-labelledby={labelId} onKeyDown={onKey}>
      {options.map((option) => (
        <button key={option} type="button" role="radio" aria-checked={value === option} tabIndex={value === option || (value === null && option === 'yes') ? 0 : -1} onClick={() => { onChange(option); }}>
          {m.results[option]}
        </button>
      ))}
    </div>
  );
}

interface ScorecardProps {
  readonly review: Review;
  readonly saving: boolean;
  readonly readOnlyReason: 'own_call' | 'role' | null;
  readonly onSave: (draft: Draft) => void;
  readonly onDirty: (dirty: boolean) => void;
}

/** Keyed by the server version by the parent: a new server copy remounts it, so the form always shows what the server holds. */
function Scorecard({ review, saving, readOnlyReason, onSave, onDirty }: ScorecardProps) {
  const [start] = useState(() => fromCard(review.scorecard));
  const [draft, setDraft] = useState(start);
  const set = (key: ItemKey, part: Partial<Draft[ItemKey]>) => {
    const next = { ...draft, [key]: { ...draft[key], ...part } };
    setDraft(next);
    onDirty(JSON.stringify(next) !== JSON.stringify(start));
  };

  if (readOnlyReason !== null) {
    return (
      <Panel title={m.review.scoreReadOnly} actions={<Pill tone="locked">{m.review.readOnlyPill}</Pill>}>
        <p className="sm"><Icon name="lock" size="sm" /> {readOnlyReason === 'own_call' ? m.review.ownCall : m.review.role}</p>
        {review.scored_by === null && <p className="sm">{m.review.notScored}</p>}
        {itemKeys.map((key) => {
          const card = review.scorecard.find((c) => c.item === key);
          return (
            <div key={key} className="q-item">
              <b>{m.items[key]}</b>
              <ResultPill result={card?.score ?? null} />
              {card && card.comment !== '' && <span className="sm q-note"><UntrustedText text={card.comment} /></span>}
            </div>
          );
        })}
      </Panel>
    );
  }

  const done = itemKeys.filter((k) => draft[k].score !== null).length;
  return (
    <Panel title={m.review.score} actions={<span className="sm">{m.review.noCards}</span>}>
      <fieldset className="q-form" disabled={saving}>
        {itemKeys.map((key) => {
          const { score, comment } = draft[key];
          return (
            <div key={key} className="q-item">
              <b id={`q-${key}`}>{m.items[key]}</b>
              <ScoreRadio labelId={`q-${key}`} value={score} onChange={(next) => { set(key, { score: next }); }} />
              <textarea
                aria-label={m.review.comment(m.items[key])}
                className="in q-comment"
                maxLength={MAX_COMMENT}
                value={comment}
                onChange={(event) => { set(key, { comment: event.target.value }); }}
              />
              <span className="xs muted q-note">
                {(score === 'partly' || score === 'no') && comment === '' ? `${m.review.reasonHint}. ` : ''}
                {m.review.commentCount(comment.length, MAX_COMMENT)}
              </span>
            </div>
          );
        })}
      </fieldset>
      <div className="row q-save">
        <span className="sm">{m.review.scoredOf(done)}</span>
        <Button variant="primary" loading={saving} {...(done < itemKeys.length ? { disabledReason: m.review.scoredOf(done) } : {})} onClick={() => { onSave(draft); }}>
          {saving ? m.review.saving : m.review.save}
        </Button>
      </div>
    </Panel>
  );
}

function Detail({ review, onDirty }: { readonly review: Review; readonly onDirty: (dirty: boolean) => void }) {
  const score = useScore(review.call_id);
  const toast = useToast();
  const [conflict, setConflict] = useState<Draft | null>(null);
  const [refused, setRefused] = useState<'own_call' | 'role' | null>(null);
  const started = Date.parse(review.started_at);
  const turns = review.transcript.map((t) => ({ at: new Date(started + t.at * 1000).toISOString(), who: t.who, text: t.text }));
  const reason = refused ?? (review.can_score ? null : (review.can_score_reason ?? 'role'));
  // An agent's view has no verdict at all; a missing verdict for anyone else means the agent did not run.
  const showVerdict = review.quality_verdict !== null || review.can_score_reason !== 'role';
  const save = (draft: Draft) => {
    setConflict(null);
    score.mutate(
      { expectedVersion: review.version, scores: itemKeys.map((k) => ({ item: k, score: draft[k].score ?? 'yes', comment: draft[k].comment })) },
      {
        onSuccess: () => { onDirty(false); toast.push({ tone: 'success', title: m.review.saved }); },
        onError: (error) => {
          if (!isApiError(error)) return;
          if (error.status === 409) setConflict(draft);
          else if (error.forbidden) setRefused(error.code === 'own_call' ? 'own_call' : 'role');
        },
      },
    );
  };
  const failed = score.isError && isApiError(score.error) && score.error.status !== 409 && !score.error.forbidden ? score.error : null;

  return (
    <div className="q-cols">
      <Panel title={m.review.transcript} actions={<Pill tone="warning">{m.review.callerUntrusted}</Pill>}>
        <p className="xs muted">{m.review.transcriptCaption}</p>
        <Transcript turns={turns} />
      </Panel>
      <aside className="q-aside" aria-label="Review">
        {showVerdict && (
          <Panel title={m.review.verdict} actions={<Pill tone="ai">{m.review.verdictPill}</Pill>}>
            {review.quality_verdict === null ? (
              <p className="sm">{m.review.noVerdict}</p>
            ) : (
              <>
                {review.quality_verdict.items.map((i) => (
                  <div key={i.item} className="q-item"><span>{m.items[i.item]}</span><ResultPill result={i.result} /><span className="sm q-note"><UntrustedText text={i.note} /></span></div>
                ))}
                <p className="sm"><UntrustedText text={m.review.summary(review.quality_verdict.summary)} /></p>
              </>
            )}
          </Panel>
        )}
        {conflict !== null && (
          <Banner tone="warning" role="alert" title={m.review.conflict.title} action={
            <details><summary>{m.review.yourEdits}</summary>
              <ul>{itemKeys.map((k) => <li key={k}>{m.items[k]}: {conflict[k].score === null ? 'Not scored' : m.results[conflict[k].score]}{conflict[k].comment !== '' && <> <UntrustedText text={conflict[k].comment} /></>}</li>)}</ul>
            </details>
          }>{m.review.conflict.body}</Banner>
        )}
        {failed && <Problem error={failed} onRetry={() => { score.reset(); }} />}
        <Scorecard key={review.version} review={review} saving={score.isPending} readOnlyReason={reason} onSave={save} onDirty={onDirty} />
        <Panel title={m.review.signals}>
          <div className="row q-pills">
            {review.signals.length === 0 && <span className="sm muted">{m.review.noSignals}</span>}
            {review.signals.map((s, i) => (
              <span key={`${s.code}-${String(i)}`} className="row q-pills"><Pill tone="unverified" icon="activity">{m.review.signalNames[s.code] ?? <UntrustedText text={s.code} />}</Pill>{mmss(s.at)}</span>
            ))}
          </div>
          <dl className="q-kv">
            {Object.entries(review.timings).map(([k, v]) => (<div key={k}><dt>{m.review.timingNames[k] ?? <UntrustedText text={k} />}</dt><dd className="mono">{m.review.seconds(v)}</dd></div>))}
          </dl>
        </Panel>
        <Panel title={m.review.actions}>
          {review.actions.length === 0 && <span className="sm muted">{m.review.noActions}</span>}
          {review.actions.map((a, i) => (
            <div key={`${a.tool}-${String(i)}`} className="row q-pills">
              <span className="mono"><UntrustedText text={a.tool} /></span>{mmss(a.at)}
              {a.outcome === 'done' ? <Pill tone="verified" icon="check">{m.review.outcomes['done']}</Pill>
                : a.outcome === 'refused' ? <Pill tone="warning">{m.review.outcomes['refused']}</Pill>
                : a.outcome === 'failed' ? <Pill tone="danger">{m.review.outcomes['failed']}</Pill>
                : <Pill tone="unverified"><UntrustedText text={a.outcome} /></Pill>}
            </div>
          ))}
        </Panel>
        <Panel title={m.review.trace}>
          {review.trace_url !== null && /^https?:\/\//.test(review.trace_url) ? (
            <><ExternalLink href={review.trace_url}>{m.review.openTrace}</ExternalLink> <span className="sm">{m.review.newTab}</span></>
          ) : <span className="sm muted">{m.review.noTrace}</span>}
        </Panel>
      </aside>
    </div>
  );
}

export default function QualityReviewScreen() {
  const { cid } = useParams('/quality/:cid');
  const { navigate } = useRouter();
  const query = useReview(cid);
  const dirty = useRef(false);
  const [leaving, setLeaving] = useState(false);
  const review = query.data;
  const back = (
    <a href="/quality" onClick={(event) => { event.preventDefault(); if (dirty.current) setLeaving(true); else navigate('/quality'); }}>{m.review.back}</a>
  );

  return (
    <div className="q">
      {review ? (
        <PageHeader
          back={back}
          title={<span className="mono"><UntrustedText text={review.caller_label} /></span>}
          status={(
            <>
              <UntrustedText text={review.line} />
              <span className="sm mono">{formatDateTime(review.started_at)} to {formatClock(review.ended_at).slice(0, 5)}, {formatDurationWords((Date.parse(review.ended_at) - Date.parse(review.started_at)) / 1000)}</span>
              <Pill tone="locked" icon="eye">{m.review.audited}</Pill>
              {review.scored_by !== null && review.scored_at !== null && <span className="sm">{m.review.scoredBy(review.scored_by, hhmm(review.scored_at))}</span>}
            </>
          )}
        />
      ) : !query.isError && back}
      {review && <p className="sm"><Icon name="info" size="sm" /> {m.review.auditNotice}</p>}
      {review && query.isError && <Problem error={query.error} onRetry={() => { void query.refetch(); }} />}
      {review ? (
        <Detail review={review} onDirty={(next) => { dirty.current = next; }} />
      ) : query.isError ? (
        <Problem
          error={query.error}
          onRetry={() => { void query.refetch(); }}
          callMissing={<EmptyState title={m.review.notFound.title} action={back}>{m.review.notFound.body}</EmptyState>}
        />
      ) : (
        <SkeletonRows label={m.review.loading} />
      )}
      <ConfirmDialog
        open={leaving}
        title={m.review.leave.title}
        consequence={m.review.leave.consequence}
        confirmLabel={m.review.leave.confirm}
        onConfirm={() => { dirty.current = false; navigate('/quality'); }}
        onCancel={() => { setLeaving(false); }}
      />
    </div>
  );
}
