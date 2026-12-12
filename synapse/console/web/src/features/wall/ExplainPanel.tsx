import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError } from '@/api';
import { agentLabel, Banner, Button, DroppedNote, ErrorState, ForbiddenState, Panel, Pill, SkeletonRows, Table, formatClock, formatVersion, type Column } from '@/ui';
import { explainMessages as m } from './explainMessages';
import { useCallExplain, type CallExplain, type Decision, type ExplainTurn, type GraphNode, type Observed, type ObserverSummary, type PostCallReview, type StaffReview, type WorkerEvent } from './explainQueries';

/** snake_case and kebab-case codes from the server, in plain words: lost_card is "Lost card". */
const plain = (code: string): string => {
  const text = code.replace(/[_-]/g, ' ').trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
};
const usd = (v: number) => `$${v.toFixed(v < 0.01 && v > 0 ? 5 : 4)}`;
const secs = (values: readonly number[]) => values.map((s) => s.toFixed(2)).join(' + ');
const when = (t: ExplainTurn) => (t.at === null ? m.unknownTime : formatClock(t.at));
const keyOf = (t: ExplainTurn) => (t.seq === null ? 'after' : String(t.seq));
const refusedCount = (t: ExplainTurn) => t.decisions.filter((d) => d.outcome === 'refused').length + t.worker.filter((w) => w.outcome === 'refused').length;

function promptText(t: ExplainTurn): string {
  const p = t.prompt;
  if (p?.agent == null) return m.noPrompt;
  return p.version === null ? plain(agentLabel(p.agent)) : `${plain(agentLabel(p.agent))} ${formatVersion(p.version)}`;
}

function Section({ title, level: Heading = 'h4', children }: { readonly title: string; readonly level?: 'h3' | 'h4'; readonly children: ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="col">
      <Heading id={id} {...(Heading === 'h4' ? { className: 'sm' } : {})}>{title}</Heading>
      {children}
    </section>
  );
}

function Group({ title, children }: { readonly title: string; readonly children: ReactNode }) {
  return (
    <div className="explain-group">
      <h3>{title}</h3>
      {children}
    </div>
  );
}

const CHECKS = ['citation', 'figures', 'advice', 'currency'] as const;
const NotRecorded = () => <p className="sm muted">{m.notRecorded}</p>;

/** A studio tool row's reason is the tool's name; a refusal's reason is words with spaces. */
const toolOf = (d: Decision): string | null =>
  ['tool.check', 'tool.write', 'tool.confirm', 'tool.event'].includes(d.action) && d.outcome !== 'refused' && d.reason !== null && /^[a-z][a-z0-9_]*$/.test(d.reason) ? d.reason : null;
const actionName = (d: Decision): string => {
  const name = m.actions[d.action] ?? plain(d.action);
  const tool = toolOf(d);
  const named = tool === null ? name : `${name} (${tool})`;
  return d.by == null ? named : `${named} ${m.by(m.actor(d.by, d.byKind, d.version))}`;
};
/** The badge: a guard row by its reason, never "Allowed"; a refusal, a hold and the guard in the warning tone. */
function badge(d: Decision): { text: string; warn: boolean } | null {
  if (d.action === 'guard_flag') return { text: (d.reason === null ? undefined : m.guard[d.reason]) ?? m.guardOther, warn: true };
  if (d.outcome === null) return null;
  return { text: m.outcomes[d.outcome] ?? plain(d.outcome), warn: !['allowed', 'ok', 'changed'].includes(d.outcome) };
}

function DecisionItem({ d }: { readonly d: Decision }) {
  const b = badge(d);
  return (
    <li data-testid="explain-decision" data-action={d.action}>
      <span className="mono xs muted">{d.at === null ? m.unknownTime : formatClock(d.at)}</span>
      <span>{(d.action === 'reply_guard' && d.reason !== null ? m.replyGuard[d.reason] : undefined) ?? m.actions[d.action] ?? plain(d.action)}</span>
      {d.by != null && <span className="sm">{m.by(m.actor(d.by, d.byKind, d.version))}</span>}
      {d.action === 'tool.event' && d.outcome === 'over_limit' && <span className="sm">{m.stops['over_limit']}</span>}
      {b !== null && <Pill tone={b.warn ? 'warning' : 'verified'}>{b.text}</Pill>}
      {d.step !== null && <span className="sm muted">{m.moved(plain(d.step), null)}</span>}
      {toolOf(d) !== null ? <span className="sm mono">{m.tool(toolOf(d) ?? '')}</span> : d.reason !== null && d.action !== 'reply_guard' && <span className="sm">{m.reason}: {plain(d.reason)}</span>}
      {d.admittedBy === 'voice_only' && <span className="sm">{m.admittedByVoice}</span>}
      {d.queue != null && <span className="sm">{`${m.queue}: ${plain(d.queue)}`}</span>}
      {d.rules.length > 0 && <span className="sm">{m.rules}: {d.rules.map(plain).join(', ')}</span>}
      {d.rule != null && <span className="xs muted">{m.rule} <span className="mono">{d.rule}</span></span>}
      {d.policySha256 !== null && <span className="xs muted">{m.policy} <span className="mono" title={d.policySha256}>{d.policySha256.slice(0, 12)}</span></span>}
    </li>
  );
}

function WorkerItem({ w }: { readonly w: WorkerEvent }) {
  return (
    <li data-testid="explain-worker" data-action={w.action}>
      <span className="mono xs muted">{w.at === null ? m.unknownTime : formatClock(w.at)}</span>
      <span>{m.workerActions[w.action] ?? plain(w.action)}</span>
      <Pill tone={w.outcome === 'success' ? 'verified' : 'warning'}>{(m.workerOutcomes as Readonly<Record<string, string>>)[w.outcome] ?? plain(w.outcome)}</Pill>
      {w.tool !== null && <span className="sm mono">{m.tool(w.tool)}</span>}
      {(m.stops[w.reason ?? ''] ?? null) !== null && w.by != null ? <span className="sm">{m.stops[w.reason ?? '']}</span>
        : w.reason !== null && <span className="sm">{m.reason}: {plain(w.reason)}</span>}
      {w.by != null && <span className="sm">{m.by(m.actor(w.by, w.byKind, null))}</span>}
    </li>
  );
}

const o = m.observers;
const OBSERVED = ['guard', 'sentiment', 'quality'] as const;
const statusText = (status: string) => o.statuses[status] ?? plain(status);

/** One observer over the call in plain words: a fixed state, or how many of its due lines it saw and what became of the rest. */
function observerText(s: ObserverSummary): string {
  const fixed = o.states[s.state];
  if (fixed !== undefined) return fixed;
  if (s.observer === 'reviewer' && s.state === 'ok') return o.reviewed;
  if (s.expected === 0) return o.nothingDue;
  const missed = Object.entries(s.counts).filter(([k, n]) => k !== 'ok' && k !== 'ok_stronger' && n > 0).map(([k, n]) => `${String(n)} ${statusText(k)}`).join(', ');
  const seen = o.saw((s.counts['ok'] ?? 0) + (s.counts['ok_stronger'] ?? 0), s.expected, missed);
  return s.state === 'failing' ? o.failing(seen) : seen;
}

/** Never silent: every observer gets a row, and a call none of them reported on gets one clear notice instead. */
function ObserversSection({ observers }: { readonly observers: readonly ObserverSummary[] }) {
  if (observers.length > 0 && observers.every((s) => s.state === 'not_running')) {
    return <div data-testid="explain-observers-down"><Banner tone="warning" title={o.downTitle}>{o.down}</Banner></div>;
  }
  return (
    <Section title={o.title}>
      <ul className="detail-list" data-testid="explain-observers">
        {observers.map((s) => (
          <li key={s.observer} data-testid="explain-observer" data-observer={s.observer} data-state={s.state}>
            <span>{(o.names as Readonly<Record<string, string>>)[s.observer] ?? plain(s.observer)}</span>
            {s.state === 'ok' || s.state === 'idle' ? <span className="sm muted">{observerText(s)}</span> : <Pill tone="warning">{observerText(s)}</Pill>}
          </li>
        ))}
      </ul>
    </Section>
  );
}

/** Per reply: quiet when an observer saw every line, a warning pill per line it did not see. */
function ObservedLines({ observed }: { readonly observed: readonly Observed[] }) {
  const rows = OBSERVED.map((name) => [name, observed.filter((x) => x.observer === name)] as const).filter(([, lines]) => lines.length > 0);
  if (rows.length === 0) return <NotRecorded />;
  return (
    <ul className="detail-list">
      {rows.map(([name, lines]) => {
        const missed = lines.filter((x) => x.status !== 'ok' && x.status !== 'ok_stronger');
        return (
          <li key={name} data-testid="explain-observed" data-observer={name} data-missed={missed.length > 0 ? 'true' : 'false'}>
            <span>{o.names[name]}</span>
            {missed.length === 0 ? <span className="sm muted">{o.allSeen}</span>
              : missed.map((x, i) => <Pill key={i} tone="warning">{o.line(statusText(x.status), x.seq)}</Pill>)}
          </li>
        );
      })}
    </ul>
  );
}

const r = m.review;
function ReviewSection({ review }: { readonly review: PostCallReview }) {
  const list = (title: string, items: readonly string[] | undefined) => (items === undefined || items.length === 0 ? null : (
    <div className="col"><span className="sm">{title}</span><ul className="detail-list">{items.map((t, i) => <li key={i}><span className="sm">{t}</span></li>)}</ul></div>
  ));
  return (
    <Section title={r.title}>
      <div className="col" data-testid="explain-review" data-status={review.status}>
        {review.status !== 'ok' && <p className="sm muted">{r.status[review.status] ?? plain(review.status)}</p>}
        {review.partial === true && <p className="sm" data-testid="explain-review-partial">{r.partial}</p>}
        {review.summary !== undefined && review.summary !== '' && <p>{review.summary}</p>}
        {review.quality !== undefined && <span data-testid="explain-review-quality">{r.quality(review.quality)}{review.qualityBy ? `: ${r.qualityBy[review.qualityBy] ?? plain(review.qualityBy)}` : ''}</span>}
        {list(r.wentWell, review.wentWell)}
        {list(r.wentBadly, review.wentBadly)}
        {list(r.questions, review.questions?.map((q) => r.question(q.seq, q.about)))}
        <span className="xs mono muted" data-testid="explain-review-cost">
          {r.cost(review.model ?? r.unknownModel, review.inputTokens ?? 0, review.outputTokens ?? 0, usd(review.costUsd ?? 0))}
        </span>
      </div>
    </Section>
  );
}

function StaffReviewsSection({ reviews }: { readonly reviews: readonly StaffReview[] }) {
  return (
    <Section title={m.staffReviews.title}>
      <ul className="detail-list" data-testid="explain-staff-reviews">
        {reviews.map((v, i) => (
          <li key={i} data-outcome={v.outcome}>
            <span className="sm">{m.staffReviews.line(v.tool === null ? m.staffReviews.unknownTool : plain(v.tool), (m.staffReviews.outcomes as Readonly<Record<string, string>>)[v.outcome] ?? plain(v.outcome))}</span>
            {v.reason !== null && <span className="sm">{m.reason}: {(m.staffReviews.reasons as Readonly<Record<string, string>>)[v.reason] ?? plain(v.reason)}</span>}
            {v.note !== null && v.note !== '' && <span className="sm">{m.staffReviews.note}: {v.note}</span>}
            {v.at !== null && <span className="xs muted">{formatClock(v.at)}</span>}
          </li>
        ))}
      </ul>
    </Section>
  );
}

function TurnDetail({ turn, call }: { readonly turn: ExplainTurn; readonly call: CallExplain }) {
  const { prompt, timing, grounding } = turn;
  const score = grounding?.gateScore == null ? null : grounding.gateScore.toFixed(2);
  return (
    <>
      <Group title={m.groups.prompt}>
      {turn.seq !== null && (
        <Section title={m.sections.reply}>
          {turn.line === undefined ? <p className="sm">{m.modelReply}</p> : (
            <div className="col">
              <span data-testid="explain-line">{m.fixedLine(plain(turn.line))}</span>
              <span className="xs muted">{m.fixedLineHint}</span>
            </div>
          )}
        </Section>
      )}
      <Section title={m.sections.prompt}>
        {prompt === null ? <NotRecorded /> : (
          <div className="col">
            <span>{promptText(turn)}</span>
            {prompt.flow !== null && <span className="sm muted">{m.flow(prompt.flow)}</span>}
            {prompt.sha256 !== null && <span className="xs mono muted" title={prompt.sha256}>{prompt.sha256.slice(0, 12)}</span>}
            {prompt.releasedBy != null ? (
              <span className="sm" data-testid="explain-release">{m.released(prompt.releasedBy, prompt.releasedAt == null ? null : formatClock(prompt.releasedAt), prompt.approvedBy ?? null)}</span>
            ) : (prompt.releasedHow === 'gate' || prompt.releasedHow === 'seed') && (
              <span className="sm" data-testid="explain-release">{m.promotedBy[prompt.releasedHow](prompt.releasedAt == null ? null : formatClock(prompt.releasedAt))}</span>
            )}
            <span className="xs muted">{m.promptHint}</span>
          </div>
        )}
      </Section>
      </Group>
      <Group title={m.groups.steps}>
      <Section title={m.sections.steps}>
        {turn.steps.length === 0 ? (turn.step == null ? <NotRecorded /> : <p className="sm">{m.stayed(plain(turn.step))}</p>) : (
          <ul className="detail-list">
            {turn.steps.map((s, i) => <li key={i}><span className="mono xs muted">{s.at === null ? m.unknownTime : formatClock(s.at)}</span><span>{m.moved(plain(s.step ?? ''), s.event === null ? null : plain(s.event))}</span></li>)}
          </ul>
        )}
      </Section>
      <Section title={m.sections.decisions}>
        {call.decisions === 'unavailable' ? <p className="sm muted">{m.decisionsUnavailable}</p> : turn.decisions.length === 0 ? <NotRecorded /> : (
          <ul className="detail-list">{turn.decisions.map((d, i) => <DecisionItem key={i} d={d} />)}</ul>
        )}
      </Section>
      <Section title={m.sections.worker}>
        {call.worker === 'off' ? <p className="sm muted">{m.workerOff}</p> : turn.worker.length === 0 ? <NotRecorded /> : (
          <ul className="detail-list">{turn.worker.map((w, i) => <WorkerItem key={i} w={w} />)}</ul>
        )}
      </Section>
      {call.observers !== undefined && (
        <Section title={o.turnTitle}>
          <ObservedLines observed={turn.observed ?? []} />
          {turn.quality != null && (
            <div className="col" data-testid="explain-quality">
              <span className="sm">{o.quality(turn.quality.value, turn.quality.reason)}</span>
              {turn.quality.tools.length > 0 && (
                <ul className="detail-list">{turn.quality.tools.map((t, i) => <li key={i}><span className="sm muted">{o.toolResult(t.name, t.result)}</span></li>)}</ul>
              )}
            </div>
          )}
        </Section>
      )}
      <Section title={m.sections.knowledge}>
        {grounding === null ? <NotRecorded /> : (
          <div className="col">
            <span>{m.grounding[grounding.status](score)}</span>
            {grounding.sources.length > 0 && (
              <ul className="detail-list">
                {grounding.sources.map((s, i) => <li key={i}><span>{s.document}</span><span className="sm muted">{s.headingPath}</span>{s.effectiveDate !== null && <span className="xs mono muted">{s.effectiveDate}</span>}</li>)}
              </ul>
            )}
            {grounding.checks !== null && (
              <ul className="detail-list" aria-label={m.checksLabel}>
                {CHECKS.map((k) => {
                  const v = grounding.checks?.[k] ?? 'not_run';
                  return <li key={k}><span>{m.check(m.checks[k], (m.verdicts as Readonly<Record<string, string>>)[v] ?? plain(v))}</span></li>;
                })}
              </ul>
            )}
          </div>
        )}
      </Section>
      </Group>
      <div className="explain-group">
        <Section title={m.sections.timing} level="h3">
          {timing === null ? <NotRecorded /> : (
            <table className="explain-timings">
              <tbody>
                {([[m.timings.endOfTurn, timing.endOfTurnS === null ? [] : [timing.endOfTurnS]], [m.timings.firstAudio, timing.firstAudioS === null ? [] : [timing.firstAudioS]], [m.timings.stt, timing.sttS], [m.timings.llm, timing.llmTtftS], [m.timings.tts, timing.ttsTtfbS]] as const).map(([label, values]) => (
                  <tr key={label}><th scope="row">{label}</th><td className="mono">{values.length === 0 ? '-' : m.timings.seconds(secs(values))}</td></tr>
                ))}
                {timing.memoryReads != null && Object.keys(timing.memoryReads).length > 0 && (
                  <tr><th scope="row">{m.timings.memory}</th><td className="mono" data-testid="explain-memory-reads">{m.timings.memoryReads(timing.memoryReads)}{(timing.memorySources ?? []).length > 0 && <span className="xs muted" data-testid="explain-memory-sources"> ({m.timings.memorySources(timing.memorySources ?? [])})</span>}</td></tr>
                )}
                {timing.tools !== undefined && timing.tools.length > 0 && (
                  <tr><th scope="row">{m.timings.tools}</th><td className="mono" data-testid="explain-tool-runs">{timing.tools.map((r) => [
                    m.timings.toolRun(r.name, r.s.toFixed(2), r.attempts),
                    r.args == null || Object.keys(r.args).length === 0 ? null : `(${m.timings.toolArgs(r.args)})`,
                    r.outcome == null ? null : m.timings.toolOutcome(r.outcome),
                    r.result == null ? null : m.timings.toolResult(r.result),
                  ].filter((x) => x !== null).join(' ')).join('; ')}</td></tr>
                )}
              </tbody>
            </table>
          )}
        </Section>
      </div>
      <Group title={m.groups.model}>
        {timing !== null && (
          <dl className="kv">
            {timing.model != null && <><dt>{m.timings.model}</dt><dd className="mono" data-testid="explain-model">{timing.model}</dd></>}
            {timing.inputTokens != null && (
              <><dt>{m.timings.tokens}</dt><dd className="mono" data-testid="explain-tokens">{m.timings.tokenCounts(timing.inputTokens, (timing.cacheReadTokens ?? 0) + (timing.cacheCreationTokens ?? 0), timing.outputTokens ?? null)}</dd></>
            )}
            <dt>{m.timings.cost}</dt><dd className="mono">{timing.costUsd === undefined ? '-' : usd(timing.costUsd)}</dd>
          </dl>
        )}
        <Section title={m.sections.call}>
          <p className="sm">{call.memory === null ? m.noMemory : m.memory(call.memory.facts, call.memory.openItems)}</p>
          <p className="sm" data-testid="explain-cost">
            {call.cost === null ? m.costUnavailable : call.cost.totalUsd === null ? m.costUnpriced : m.cost(usd(call.cost.totalUsd))}
          </p>
        </Section>
      </Group>
    </>
  );
}

/** DL 9.3 Drawer: non-modal on the right, Escape closes. The caller returns focus to the opener. */
function Drawer({ title, focusKey, onClose, children }: { readonly title: string; readonly focusKey: string; readonly onClose: () => void; readonly children: ReactNode }) {
  const id = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, [focusKey]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !e.defaultPrevented) onClose(); };
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('keydown', onKey); };
  }, [onClose]);
  return createPortal(
    <div role="dialog" aria-labelledby={id} className="explain-drawer">
      <header>
        <h2 id={id} ref={heading} tabIndex={-1}>{title}</h2>
        <Button size="sm" onClick={onClose}>{m.close}</Button>
      </header>
      <div className="explain-drawer-body">{children}</div>
    </div>,
    document.body,
  );
}

/** The graph engine's node runs, oldest first: who decided each move, and the prompt version and model a node ran on. */
function GraphSection({ nodes, ended }: { readonly nodes: readonly GraphNode[]; readonly ended: boolean }) {
  const g = m.graph;
  const dash = (v: string | null | undefined) => v ?? '-';
  const columns: Column<GraphNode>[] = [
    { id: 'time', header: g.columns.time, cell: (n) => <span className="mono">{n.at === null ? m.unknownTime : formatClock(n.at)}</span> },
    { id: 'node', header: g.columns.node, cell: (n) => <span>{plain(n.step ?? n.node.replace(/__(enter|wait)$/, ''))}{n.event != null && <span className="sm muted"> ({plain(n.event)})</span>}</span> },
    { id: 'status', header: g.columns.status, cell: (n) => {
      const status = ended && n.status === 'waiting' ? 'ended' : n.status ?? 'done'; // nothing waits once the call is over
      return <Pill tone={status === 'failed' ? 'warning' : status === 'ended' ? 'unverified' : 'verified'}>{g.status[status] ?? plain(status)}</Pill>;
    } },
    { id: 'by', header: g.columns.by, cell: (n) => (n.by == null ? '-' : n.by.who == null ? (g.by[n.by.kind] ?? plain(n.by.kind)) : g.byWho(g.by[n.by.kind] ?? plain(n.by.kind), n.by.who)) },
    { id: 'prompt', header: g.columns.prompt, cell: (n) => <span className="mono">{n.prompt?.promptVersion == null ? dash(n.agent == null ? n.agent : agentLabel(n.agent)) : `${plain(agentLabel(n.prompt.promptId ?? n.agent ?? ''))} ${formatVersion(n.prompt.promptVersion)}`}</span> },
    { id: 'model', header: g.columns.model, cell: (n) => <span className="mono">{dash(n.model)}</span> },
    { id: 'took', header: g.columns.took, align: 'end', cell: (n) => <span className="mono">{n.durationMs == null ? '-' : g.ms(n.durationMs)}</span> },
  ];
  return (
    <section className="col" data-testid="explain-graph">
      <h4 className="sm">{g.title}</h4>
      <Table label={g.label} columns={columns} rows={nodes} getRowId={(n) => `${String(nodes.indexOf(n))}-${n.node}`} />
    </section>
  );
}

const st = m.story;
type Run = NonNullable<NonNullable<ExplainTurn['timing']>['tools']>[number];
const overlaps = (a: Run, runs: readonly Run[]) => {
  const from = a.from_s;
  return from != null && runs.some((b) => b !== a && b.from_s != null && from < b.from_s + b.s && b.from_s < from + a.s);
};

/** Code-written lines, never a model's: what went wrong in the whole call. */
function wrongs(call: CallExplain): string[] {
  return [
    ...call.turns.flatMap((t) => [
      ...(t.cut === true ? [st.cut] : []),
      ...t.decisions.filter((d) => d.outcome === 'refused').map((d) => st.refused(actionName(d))),
      ...t.decisions.filter((d) => d.action === 'tool.event' && d.outcome !== 'ok' && d.outcome !== 'refused' && d.outcome !== 'over_limit').map((d) => st.failed(actionName(d))),
      ...t.worker.filter((w) => w.outcome !== 'success').map((w) => (w.outcome === 'refused' ? st.refused : st.failed)(w.tool ?? m.workerActions[w.action] ?? plain(w.action))),
    ]),
    ...(call.gaps ?? []).map((g) => ((st.gaps as Readonly<Record<string, ((what: string) => string) | undefined>>)[g.code]?.(plain(g.what)) ?? plain(g.what))),
  ];
}

/** One turn after another: heard, retrieved, did, decided, said. The words come from the masked transcript. */
function StorySection({ call, callId }: { readonly call: CallExplain; readonly callId: string }) {
  const detail = useQuery(apiQuery(endpoints.call, { params: { id: callId } }));
  const words = new Map((detail.data?.transcript ?? []).map((l) => [l.seq, l.text]));
  const text = (seq: number) => words.get(seq) ?? (detail.data === undefined ? st.textPending : st.noText);
  const wrong = wrongs(call);
  return (
    <section className="col" data-testid="call-story">
      <h4 className="sm">{st.wrongTitle}</h4>
      {wrong.length === 0 ? <p className="sm muted">{st.nothingWrong}</p> : (
        <ul className="detail-list" data-testid="story-wrong">{wrong.map((w, i) => <li key={i}><Pill tone="warning">{w}</Pill></li>)}</ul>
      )}
      <h4 className="sm">{st.title}</h4>
      <ol className="detail-list">
        {call.turns.map((t, i) => {
          const runs = t.timing?.tools ?? [];
          const now = t.timing?.model ?? null;
          const was = call.turns.slice(0, i).reverse().find((x) => x.timing?.model != null)?.timing?.model ?? null;
          return (
            <li key={keyOf(t)} className="col" data-testid="story-turn">
              <span className="sm">{t.seq === null ? m.after : `${when(t)} ${promptText(t)}`}</span>
              {(t.heard ?? []).map((seq) => <span key={seq} className="sm">{st.heard}: {text(seq)}</span>)}
              {t.grounding !== null && <span className="sm muted">{t.grounding.sources.length > 0 ? st.retrieved(t.grounding.sources.map((s) => s.document).join(', ')) : st.nothingFound}</span>}
              {runs.length > 0 && <span className="sm muted">{st.did(runs.map((r) => (overlaps(r, runs) ? `${r.name} (${st.parallel})` : r.name)).join(', '))}</span>}
              {t.decisions.filter((d) => d.grant != null || d.rule != null || d.outcome === 'refused' || d.action === 'voice_verify').map((d, i) => (
                <span key={i} className="sm muted">{st.grant(actionName(d), d.outcome ?? '-', d.grant ?? null, d.tier ?? null, d.rule ?? null, d.routeReason ?? null)}</span>
              ))}
              {was !== null && now !== null && was !== now && <Pill tone="warning">{st.switched(was, now)}</Pill>}
              {(t.observed ?? []).filter((x) => x.status === 'ok_stronger').map((x) => <span key={`${x.observer}-${String(x.seq)}`} className="sm muted">{st.stronger(x.observer)}</span>)}
              {t.seq !== null && <span className="sm">{st.said(promptText(t))}: {text(t.seq)}</span>}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

/** Why the AI did what it did, one reply at a time, plus the memory, total cost and flow engine of the whole call. Shown with calls.watch. */
export function ExplainPanel({ callId, live = false }: { readonly callId: string; readonly live?: boolean }) {
  const q = useCallExplain(callId, live);
  const [openKey, setOpenKey] = useState<string | null>(null);
  const open = q.data?.turns.find((t) => keyOf(t) === openKey) ?? null; // by key: a live refetch updates the open reply
  const opener = useRef<HTMLElement | null>(null);
  const close = useCallback(() => { setOpenKey(null); opener.current?.focus(); }, []);
  const e = q.error;
  const columns: Column<ExplainTurn>[] = [
    { id: 'time', header: m.columns.time, cell: (t) => <span className="mono">{t.seq === null ? m.after : when(t)}</span> },
    { id: 'prompt', header: m.columns.prompt, cell: (t) => promptText(t) },
    { id: 'happened', header: m.columns.happened, cell: (t) => m.summary(t.decisions.length + t.worker.length, refusedCount(t)) },
    {
      id: 'open', header: m.columns.open, align: 'end',
      cell: (t) => (
        <Button size="sm" onClick={(e) => { opener.current = e.currentTarget; setOpenKey(keyOf(t)); }} aria-label={t.seq === null ? m.whyAfterLabel : m.whyLabel(when(t))}>{m.why}</Button>
      ),
    },
  ];
  return (
    <Panel title={m.title} footer={<span className="xs muted">{m.footer}</span>}>
      <div data-testid="call-explain" className="col">
        {q.data ? (
          <>
            <DroppedNote count={q.data.dropped} />
            {q.data.decisions === 'unavailable' && <Banner tone="warning" title={m.decisionsUnavailableTitle}>{m.decisionsUnavailable}</Banner>}
            {q.data.decisions === 'truncated' && <p className="sm muted">{m.decisionsTruncated}</p>}
            {q.data.decisions === 'unknown' && <p className="sm muted">{m.decisionsUnknown}</p>}
            {q.data.worker === 'unknown' && <p className="sm muted">{m.workerUnknown}</p>}
            {q.data.worker === 'unavailable' && <p className="sm muted">{m.workerUnavailable}</p>}
            {q.data.worker === 'truncated' && <p className="sm muted">{m.workerTruncated}</p>}
            {q.data.engine !== undefined && <p className="sm muted" data-testid="explain-engine">{m.engine(m.engines[q.data.engine])}</p>}
            {q.data.turns.length > 0 && <StorySection call={q.data} callId={callId} />}
            {q.data.observers !== undefined && <ObserversSection observers={q.data.observers} />}
            {q.data.review !== undefined && <ReviewSection review={q.data.review} />}
            {q.data.graph != null && q.data.graph.length > 0 && <GraphSection nodes={q.data.graph} ended={!live} />}
            {q.data.reviews !== undefined && q.data.reviews.length > 0 && <StaffReviewsSection reviews={q.data.reviews} />}
            {q.data.turns.length === 0 ? (
              <p className="sm muted" data-testid="call-explain-empty">{m.empty}</p>
            ) : (
              <Table
                label={m.label}
                columns={columns}
                rows={q.data.turns}
                getRowId={keyOf}
                rowAttrs={(t) => ({ 'data-testid': 'call-explain-row', 'data-seq': keyOf(t) })}
              />
            )}
            {open !== null && (
              <Drawer title={open.seq === null ? m.dialogAfterTitle : m.dialogTitle(when(open))} focusKey={keyOf(open)} onClose={close}>
                <TurnDetail turn={open} call={q.data} />
              </Drawer>
            )}
          </>
        ) : q.isError ? (
          isApiError(e) && e.forbidden ? (
            <ForbiddenState>{m.forbidden}</ForbiddenState>
          ) : (
            <div data-testid="call-explain-error">
              <ErrorState title={m.errorTitle} onRetry={() => { void q.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>{m.errorBody}</ErrorState>
            </div>
          )
        ) : (
          <SkeletonRows label={m.loading} />
        )}
      </div>
    </Panel>
  );
}
