/** The call as a story: gist and counts, a step blueprint, the picked step, and the evidence behind one line of it. */
import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { flushSync } from 'react-dom';
import type { CallDetail } from '@/api';
import { Banner, Button, Dialog, DroppedNote, DialogBody, DialogFooter, Icon, Pill, SkeletonRows, StatTile, UntrustedText, cx, formatClock, timeMs, toneClass } from '@/ui';
import { useCallExplain, type PostCallReview } from './explainQueries';
import { buildStory, type Act, type Finding, type Row, type Step, type Story } from './story';
import { storyMessages as m } from './storyMessages';
import { wallTestIds } from './testIds';
import './story.css';

interface Evidence {
  readonly title: string;
  readonly quote: string;
  readonly rows: readonly Row[];
  readonly history: Finding['history'];
}
const MOOD_Y: Readonly<Record<string, number>> = { calm: 20, frustrated: 50, angry: 78, distressed: 78 };
const time = (at: string | null) => (at === null || timeMs(at) === null ? null : formatClock(at));

function Gist({ story, onPick }: { readonly story: Story; readonly onPick: (key: string) => void }) {
  return (
    <section className="panel story-gist" aria-label={m.gistLabel}>
      <p data-testid={wallTestIds.storyGist}>{story.gist}</p>
      <div className="story-counts">
        {story.counts.map((c) => (
          <button key={c.key} type="button" className={cx('story-count', c.tone !== null && toneClass(c.tone))} disabled={c.target === null} data-count={c.key} onClick={() => { if (c.target !== null) onPick(c.target); }}>
            <StatTile value={c.value} label={c.label} />
          </button>
        ))}
      </div>
    </section>
  );
}

/** Consecutive steps with the same speaking agent share one band. */
function bands(steps: readonly Step[]) {
  const out: { from: number; span: number; step: Step }[] = [];
  steps.forEach((step, i) => {
    const last = out.at(-1);
    if (last?.step.kind === 'turn' && step.kind === 'turn' && last.step.agent === step.agent && last.step.version === step.version) last.span += 1;
    else out.push({ from: i, span: 1, step });
  });
  return out;
}

function Blueprint({ story, chat, selected, follow, onPick }: { readonly story: Story; readonly chat: boolean; readonly selected: string; readonly follow: boolean; readonly onPick: (key: string) => void }) {
  const grid = useRef<HTMLDivElement>(null);
  const total = story.steps.length;
  // Until a step is picked, a long call shows its newest end. Sideways only: the page itself never moves on a refetch.
  useEffect(() => { if (follow && grid.current) grid.current.scrollLeft = grid.current.scrollWidth; }, [follow, total]);
  const { steps, review } = story;
  const turns = steps.filter((s) => s.kind === 'turn');
  const points = turns.flatMap((s, i) => (s.mood === null ? [] : [`${String(((i + 0.5) / turns.length) * 100)},${String(MOOD_Y[s.mood] ?? 50)}`]));
  const at = (column: number, row: number): CSSProperties => ({ gridColumn: column + 2, gridRow: row });
  return (
    <section className="panel" aria-label={m.title}>
      <header className="story-head">
        <h2>{m.title}</h2>
        <span className="sm muted">{m.hint}</span>
      </header>
      <div className="story-bp" ref={grid}>
        {Object.values(m.lanes).map(([name, note], i) => (
          <div key={name} className="story-lane" style={{ gridRow: i + 1 }}><b>{name}</b><span>{note}</span></div>
        ))}
        {bands(steps).map(({ from, span, step }) => (
          <div key={step.key} className={cx('story-band', toneClass(step.kind === 'ended' ? 'unverified' : 'ai'))} style={{ gridColumn: `${String(from + 2)} / span ${String(span)}`, gridRow: 1 }}>
            {step.kind === 'turn' ? (
              <><span className="story-who"><Icon name="bot" size="sm" />{step.agent === null ? m.unknownAgent : m.band(step.agent)}</span>{step.version !== null && <span className="mono xs">{m.instructions(step.version)}</span>}</>
            ) : <span>{step.kind === 'ended' ? m.endedBand(chat) : m.afterBand}</span>}
          </div>
        ))}
        {points.length > 1 && (
          <svg className="story-mood-line" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true" style={{ gridColumn: `2 / span ${String(turns.length)}` }}>
            <polyline points={points.join(' ')} />
          </svg>
        )}
        {steps.map((step, i) => {
          const raised = step.findings.filter((f) => f.raised);
          const ran = step.findings.filter((f) => f.ran);
          return (
            <div key={step.key} className="story-column">
              <button type="button" className={cx('story-step', step.tone !== null && toneClass(step.tone))} style={at(i, 2)} aria-pressed={step.key === selected} data-testid={wallTestIds.storyStep} onClick={() => { onPick(step.key); }}>
                <span className="story-n"><Icon name={step.icon} size="sm" />{i + 1}{time(step.at) !== null && ` · ${time(step.at) ?? ''}`}</span>
                <strong>{step.title}</strong>
                <span className="story-line">{step.sentence}</span>
              </button>
              <div className="story-mood" style={at(i, 3)}>
                {step.mood !== null && (
                  <span className={cx('story-dot', toneClass(step.mood === 'calm' ? 'verified' : step.mood === 'frustrated' ? 'warning' : 'danger'))} style={{ top: `${String(MOOD_Y[step.mood] ?? 50)}%` }}>
                    {m.values['sentiment']?.[step.mood] ?? step.mood}
                  </span>
                )}
              </div>
              <div className="story-cell" style={at(i, 4)}>
                {step.kind === 'review' ? review?.quality !== undefined && <Pill tone="ai" icon="list">{m.reviewer(review.quality)}</Pill>
                  : raised.length > 0 ? raised.map((f) => <Pill key={`${f.watcher}-${String(f.line)}`} tone={f.tone ?? 'warning'} icon="eye">{f.watcher === 'quality' ? m.answerShort(f.value) : f.value}</Pill>)
                  : ran.length > 0 && <span className="story-quiet"><Icon name="check" size="sm" />{ran.every((f) => f.known) ? m.allFine(ran.length) : m.ran(ran.length)}</span>}
              </div>
              <div className="story-cell" style={at(i, 5)}>
                {step.acts.map((a, k) => a.pill !== null && <Pill key={k} tone={a.tone ?? 'ai'} icon={a.icon} emphasis="solid">{a.pill}</Pill>)}
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function Item({ icon, title, tone, text, pill, quiet, onOpen }: {
  readonly icon: Act['icon']; readonly title: string; readonly tone: Act['tone']; readonly text: string; readonly pill?: string; readonly quiet?: boolean; readonly onOpen: () => void;
}) {
  return (
    <button type="button" className={cx('story-item', tone !== null && toneClass(tone), quiet === true && 'quiet')} onClick={onOpen} aria-haspopup="dialog">
      <Icon name={icon} size="sm" />
      <b>{title}</b>
      {pill === undefined ? <Icon name="chevron-right" size="sm" /> : <span className="story-value">{pill}</span>}
      {text !== '' && <span className="story-text"><UntrustedText text={text} /></span>}
    </button>
  );
}

function Column({ title, children }: { readonly title: string; readonly children: ReactNode }) {
  return <section><h3>{title}</h3>{children}</section>;
}

function ReviewColumns({ review, onOpen }: { readonly review: PostCallReview; readonly onOpen: (e: Evidence) => void }) {
  const r = m.review;
  const list = (all: readonly string[]) => { const items = all.filter((t) => t.replace(/[\s"'“”‘’]/g, '') !== ''); return (items.length === 0 ? <p className="muted">{r.nothing}</p> : <ul>{items.map((t, i) => <li key={i}><UntrustedText text={t} /></li>)}</ul>); };
  const e = m.evidence;
  return (
    <>
      <Column title={r.score}>
        {review.quality === undefined ? <p className="muted">{r.noScore}</p> : <p><span className="story-score">{review.quality}</span> <span className="muted">{r.outOf}</span></p>}
        <Item icon="list" title={r.how} tone={null} text={r.howText} onOpen={() => {
          onOpen({ title: r.how, quote: r.howText, history: [], rows: [
            [e.recorded, e.kinds.review],
            ...(review.model === undefined ? [] : [[e.model, review.model] as Row]),
            ...(review.inputTokens === undefined ? [] : [[e.tokens, e.tokenCounts(review.inputTokens, review.outputTokens ?? 0)] as Row]),
            ...(review.costUsd === undefined ? [] : [[e.cost, `$${review.costUsd.toFixed(4)}`] as Row]),
          ] });
        }} />
      </Column>
      <Column title={r.summary}>{review.summary === undefined || review.summary === '' ? <p className="muted">{r.nothing}</p> : <p><UntrustedText text={review.summary} /></p>}</Column>
      <Column title={r.wentWell}>
        {list(review.wentWell ?? [])}
        <h3>{r.wentBadly}</h3>
        {list(review.wentBadly ?? [])}
        <h3>{r.questions}</h3>
        {list((review.questions ?? []).map((q) => q.about))}
      </Column>
    </>
  );
}

function StepColumns({ step, onOpen }: { readonly step: Step; readonly onOpen: (e: Evidence) => void }) {
  const d = m.detail;
  const findings = [...step.findings].sort((a, b) => Number(b.raised) - Number(a.raised));
  return (
    <>
      <Column title={d.said}>
        {step.said.length === 0 && <p className="muted">{step.kind === 'ended' ? step.sentence : d.nothingSaid}</p>}
        {step.said.map((line, i) => (
          <div key={i} className={cx('story-say', line.who === 'caller' ? 'caller' : 'agent')}>
            <small><Icon name={line.who === 'caller' ? 'user' : line.who === 'person' ? 'headset' : 'bot'} size="sm" />{line.who === 'agent' ? (line.agent === null ? m.unknownAgent : m.band(line.agent)) : line.who === 'person' && line.person ? line.person : d.speakers[line.who ?? 'other']}</small>
            {line.text === null ? <span className="muted">{d.noText}</span> : <UntrustedText text={line.text} />}
          </div>
        ))}
      </Column>
      <Column title={d.concluded}>
        {findings.length === 0 && <p className="muted">{d.nothingToCheck}</p>}
        {findings.map((f) => {
          const title = m.watchers[f.watcher];
          return (
            <Item key={`${f.watcher}-${String(f.line)}`} icon={f.watcher === 'guard' ? 'shield-check' : f.watcher === 'sentiment' ? 'activity' : 'eye'} title={title} tone={f.tone} text={f.raised || !f.ran || f.code === 'unverifiable' ? f.reason : ''} pill={f.value} quiet={!f.raised}
              onOpen={() => { onOpen({ title: `${title}: ${f.value}`, quote: f.reason, rows: f.rows, history: f.history }); }} />
          );
        })}
      </Column>
      <Column title={d.did}>
        {step.acts.length === 0 && <p className="muted">{d.nothingNeeded}</p>}
        {step.acts.map((a, i) => (
          <Item key={i} icon={a.icon} title={a.title} tone={a.tone} text={a.text} quiet={a.quiet}
            onOpen={() => { onOpen({ title: a.title, quote: a.text, rows: a.rows, history: [] }); }} />
        ))}
      </Column>
    </>
  );
}

export function CallStory({ call, turns }: { readonly call: CallDetail; readonly turns: Readonly<CallDetail['transcript']> }) {
  const query = useCallExplain(call.id, call.state !== 'ended', call.endedAt ?? null);
  const [picked, setPicked] = useState<string | null>(null); // null: follow the newest step
  const [evidence, setEvidence] = useState<Evidence | null>(null);
  const section = useRef<HTMLElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  const data = query.data;
  const story = useMemo(() => (data ? buildStory(call, data, turns) : null), [call, data, turns]);

  if (!data || !story) {
    return query.isError ? <p className="sm muted">{m.unavailable}</p> : <SkeletonRows label={m.loading} />;
  }
  const index = Math.max(0, picked === null ? story.steps.length - 1 : story.steps.findIndex((s) => s.key === picked));
  const step = story.steps[index];
  if (step === undefined) return <p className="sm muted">{m.empty}</p>;

  const pick = (key: string) => {
    flushSync(() => { setPicked(key); });
    const still = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    section.current?.scrollIntoView({ block: 'nearest', behavior: still ? 'auto' : 'smooth' });
    heading.current?.focus({ preventScroll: true });
  };
  const near = (offset: number) => story.steps[index + offset]?.key;
  const go = (offset: number) => { const key = near(offset); if (key !== undefined) pick(key); };

  return (
    <div className="story" data-testid={wallTestIds.story}>
      {query.isError && <Banner tone="warning" title={m.stale} />}
      <DroppedNote count={data.dropped} />
      <Gist story={story} onPick={pick} />
      <Blueprint story={story} chat={call.channel === 'chat'} selected={step.key} follow={picked === null} onPick={pick} />
      <section className="panel story-detail" ref={section}>
        <header className="story-head">
          <h2 ref={heading} tabIndex={-1}>{m.detail.head(index + 1, story.steps.length, step.title)}</h2>
          {time(step.at) !== null && <span className="sm muted">{time(step.at)}</span>}
          <span className="grow" />
          <Button size="sm" reasonAs="tooltip" {...(near(-1) === undefined ? { disabledReason: m.detail.first } : {})} onClick={() => { go(-1); }}>{m.detail.previous}</Button>
          <Button size="sm" reasonAs="tooltip" {...(near(1) === undefined ? { disabledReason: m.detail.last } : {})} onClick={() => { go(1); }}>{m.detail.next}</Button>
        </header>
        <div className="story-cols">
          {step.kind === 'review' && story.review !== null ? <ReviewColumns review={story.review} onOpen={setEvidence} /> : <StepColumns step={step} onOpen={setEvidence} />}
        </div>
      </section>
      <Dialog open={evidence !== null} onClose={() => { setEvidence(null); }} title={evidence?.title ?? ''}>
        {evidence !== null && (
          <>
            <DialogBody>
              {evidence.quote !== '' && <blockquote className="story-quote"><UntrustedText text={evidence.quote} /></blockquote>}
              <dl className="story-rows">
                {evidence.rows.map(([term, value], i) => <div key={i}><dt>{term}</dt><dd>{value}</dd></div>)}
              </dl>
              {evidence.history.length > 1 && (
                <>
                  <h4 className="sm">{m.evidence.history}</h4>
                  <ol className="story-history">
                    {evidence.history.map((h, i) => <li key={i}><b>{h.value}</b>{time(h.at) !== null && <span className="xs muted"> {time(h.at)}</span>}<p className="sm"><UntrustedText text={h.reason} /></p></li>)}
                  </ol>
                </>
              )}
            </DialogBody>
            <DialogFooter><Button onClick={() => { setEvidence(null); }}>{m.evidence.close}</Button></DialogFooter>
          </>
        )}
      </Dialog>
    </div>
  );
}
