import { Fragment, useId, useState, type ReactNode } from 'react';
import { isApiError } from '@/api';
import { Banner, Button, Dialog, DialogBody, DialogFooter, ErrorState, ForbiddenState, Panel, Pill, SkeletonRows, Table, formatClock, formatVersion, type Column } from '@/ui';
import { explainMessages as m } from './explainMessages';
import { useCallExplain, type CallExplain, type Decision, type ExplainTurn, type WorkerEvent } from './explainQueries';

/** snake_case and kebab-case codes from the server, in plain words: front_door is "Front door". */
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
  return p.version === null ? plain(p.agent) : `${plain(p.agent)} ${formatVersion(p.version)}`;
}

function Section({ title, children }: { readonly title: string; readonly children: ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="col">
      <h4 id={id} className="sm">{title}</h4>
      {children}
    </section>
  );
}

const CHECKS = ['citation', 'figures', 'advice', 'currency'] as const;
const NotRecorded = () => <p className="sm muted">{m.notRecorded}</p>;

/** The badge: a guard row by its reason, never "Allowed"; a refusal, a hold and the guard in the warning tone. */
function badge(d: Decision): { text: string; warn: boolean } | null {
  if (d.action === 'guard_flag') return { text: (d.reason === null ? undefined : m.guard[d.reason]) ?? m.guardOther, warn: true };
  if (d.outcome === null) return null;
  return { text: m.outcomes[d.outcome] ?? plain(d.outcome), warn: d.outcome !== 'allowed' };
}

function DecisionItem({ d }: { readonly d: Decision }) {
  const b = badge(d);
  return (
    <li data-testid="explain-decision" data-action={d.action}>
      <span className="mono xs muted">{d.at === null ? m.unknownTime : formatClock(d.at)}</span>
      <span>{m.actions[d.action] ?? plain(d.action)}</span>
      {b !== null && <Pill tone={b.warn ? 'warning' : 'verified'}>{b.text}</Pill>}
      {d.step !== null && <span className="sm muted">{m.moved(plain(d.step), null)}</span>}
      {d.reason !== null && <span className="sm">{m.reason}: {plain(d.reason)}</span>}
      {d.rules.length > 0 && <span className="sm">{m.rules}: {d.rules.map(plain).join(', ')}</span>}
      {d.policySha256 !== null && <span className="xs muted">{m.policy} <span className="mono" title={d.policySha256}>{d.policySha256.slice(0, 12)}</span></span>}
    </li>
  );
}

function WorkerItem({ w }: { readonly w: WorkerEvent }) {
  return (
    <li data-testid="explain-worker" data-action={w.action}>
      <span className="mono xs muted">{w.at === null ? m.unknownTime : formatClock(w.at)}</span>
      <span>{m.workerActions[w.action] ?? plain(w.action)}</span>
      <Pill tone={w.outcome === 'success' ? 'verified' : 'warning'}>{m.workerOutcomes[w.outcome]}</Pill>
      {w.tool !== null && <span className="sm mono">{m.tool(w.tool)}</span>}
      {w.reason !== null && <span className="sm">{m.reason}: {plain(w.reason)}</span>}
    </li>
  );
}

function TurnDetail({ turn, call }: { readonly turn: ExplainTurn; readonly call: CallExplain }) {
  const { prompt, timing, grounding } = turn;
  const score = grounding?.gateScore == null ? null : grounding.gateScore.toFixed(2);
  return (
    <>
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
            <span className="xs muted">{m.promptHint}</span>
          </div>
        )}
      </Section>
      <Section title={m.sections.steps}>
        {turn.steps.length === 0 ? <NotRecorded /> : (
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
                  return <li key={k}><span>{m.check(m.checks[k], m.verdicts[v])}</span></li>;
                })}
              </ul>
            )}
          </div>
        )}
      </Section>
      <Section title={m.sections.timing}>
        {timing === null ? <NotRecorded /> : (
          <dl className="kv">
            {([[m.timings.endOfTurn, timing.endOfTurnS === null ? [] : [timing.endOfTurnS]], [m.timings.firstAudio, timing.firstAudioS === null ? [] : [timing.firstAudioS]], [m.timings.stt, timing.sttS], [m.timings.llm, timing.llmTtftS], [m.timings.tts, timing.ttsTtfbS]] as const).map(([label, values]) => (
              <Fragment key={label}><dt>{label}</dt><dd className="mono">{values.length === 0 ? '-' : m.timings.seconds(secs(values))}</dd></Fragment>
            ))}
            <dt>{m.timings.cost}</dt><dd className="mono">{timing.costUsd === undefined ? '-' : usd(timing.costUsd)}</dd>
          </dl>
        )}
      </Section>
      <Section title={m.sections.call}>
        <p className="sm">{call.memory === null ? m.noMemory : m.memory(call.memory.facts, call.memory.openItems)}</p>
        <p className="sm" data-testid="explain-cost">
          {call.cost === null ? m.costUnavailable : call.cost.totalUsd === null ? m.costUnpriced : m.cost(usd(call.cost.totalUsd))}
        </p>
      </Section>
    </>
  );
}

/**
 * Why the AI did what it did, one reply at a time: whether code said a fixed line, the prompt in use, flow steps, checks and
 * actions with their reasons and guard rules, the agent worker's tool outcomes and faults, the knowledge that backed the reply,
 * its timings and voice model cost. Memory, total cost and the flow engine are for the whole call. Shown with calls.watch.
 */
export function ExplainPanel({ callId, live = false }: { readonly callId: string; readonly live?: boolean }) {
  const q = useCallExplain(callId, live);
  const [openKey, setOpenKey] = useState<string | null>(null);
  const open = q.data?.turns.find((t) => keyOf(t) === openKey) ?? null; // by key: a live refetch updates the open reply
  const setOpen = (t: ExplainTurn | null) => { setOpenKey(t === null ? null : keyOf(t)); };
  const e = q.error;
  const columns: Column<ExplainTurn>[] = [
    { id: 'time', header: m.columns.time, cell: (t) => <span className="mono">{t.seq === null ? m.after : when(t)}</span> },
    { id: 'prompt', header: m.columns.prompt, cell: (t) => promptText(t) },
    { id: 'happened', header: m.columns.happened, cell: (t) => m.summary(t.decisions.length + t.worker.length, refusedCount(t)) },
    {
      id: 'open', header: m.columns.open, align: 'end',
      cell: (t) => (
        <Button size="sm" onClick={() => { setOpen(t); }} aria-label={t.seq === null ? m.whyAfterLabel : m.whyLabel(when(t))}>{m.why}</Button>
      ),
    },
  ];
  return (
    <Panel title={m.title} footer={<span className="xs muted">{m.footer}</span>}>
      <div data-testid="call-explain" className="col">
        {q.data ? (
          <>
            {q.data.decisions === 'unavailable' && <Banner tone="warning" title={m.decisionsUnavailableTitle}>{m.decisionsUnavailable}</Banner>}
            {q.data.decisions === 'truncated' && <p className="sm muted">{m.decisionsTruncated}</p>}
            {q.data.worker === 'unavailable' && <p className="sm muted">{m.workerUnavailable}</p>}
            {q.data.worker === 'truncated' && <p className="sm muted">{m.workerTruncated}</p>}
            {q.data.engine !== undefined && <p className="sm muted" data-testid="explain-engine">{m.engine(m.engines[q.data.engine])}</p>}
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
            <Dialog open={open !== null} onClose={() => { setOpen(null); }} title={open?.seq == null ? m.dialogAfterTitle : m.dialogTitle(when(open))}>
              {open !== null && (
                <>
                  <DialogBody><TurnDetail turn={open} call={q.data} /></DialogBody>
                  <DialogFooter><Button onClick={() => { setOpen(null); }}>{m.close}</Button></DialogFooter>
                </>
              )}
            </Dialog>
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
