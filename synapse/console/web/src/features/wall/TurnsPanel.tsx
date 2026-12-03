import type { ReactNode } from 'react';
import { isApiError } from '@/api';
import { ErrorState, ForbiddenState, Panel, Pill, SkeletonRows, Table, formatClock, type Column } from '@/ui';
import { turnsMessages as m } from './turnsMessages';
import { useCallTurns, type ContextEvent, type TurnTiming } from './turnsQueries';

const secs = (s: number) => s.toFixed(2);
const count = new Intl.NumberFormat('en');
const none = <span className="muted">{m.none}</span>;

/** One value, or each model request's value in order; a dash when nothing was measured (never a 0). */
function Seconds({ values }: { readonly values: readonly number[] }) {
  return values.length === 0 ? none : <span className="mono">{values.map(secs).join(' + ')}</span>;
}

/** The turn's whole model input (uncached, cache read, cache write), the share read from the cache, and what it wrote. */
function Tokens({ t }: { readonly t: TurnTiming }) {
  if (t.inputTokens === undefined) return none;
  const read = t.cacheReadTokens ?? 0;
  const written = t.cacheCreationTokens ?? 0;
  const total = t.inputTokens + read + written;
  return <span className="mono">{m.tokens(count.format(total), total === 0 ? 0 : Math.round((read / total) * 100), written === 0 ? null : count.format(written))}</span>;
}

/** A turn, or a marker where the worker compacted the agent's context. */
type Row = { readonly turn: TurnTiming } | { readonly context: ContextEvent; readonly n: number };
const when = (at: string | null) => <span className="mono">{at === null ? m.unknownTime : formatClock(at)}</span>;
const onTurn = (cell: (t: TurnTiming) => ReactNode) => (r: Row) => ('turn' in r ? cell(r.turn) : null);

const columns: Column<Row>[] = [
  {
    id: 'time', header: m.columns.time,
    cell: (r) => ('turn' in r ? when(r.turn.at) : (
      <>{when(r.context.at)} <Pill tone={r.context.kind === 'compacted' ? 'ai' : 'warning'}>{m.context[r.context.kind]}</Pill></>
    )),
  },
  { id: 'endOfTurn', header: m.columns.endOfTurn, align: 'end', cell: onTurn((t) => <Seconds values={t.endOfTurnS === null ? [] : [t.endOfTurnS]} />) },
  { id: 'firstAudio', header: m.columns.firstAudio, align: 'end', cell: onTurn((t) => <Seconds values={t.firstAudioS === null ? [] : [t.firstAudioS]} />) },
  { id: 'stt', header: m.columns.stt, align: 'end', cell: onTurn((t) => <Seconds values={t.sttS} />) },
  { id: 'llm', header: m.columns.llm, align: 'end', cell: onTurn((t) => <Seconds values={t.llmTtftS} />) },
  { id: 'tts', header: m.columns.tts, align: 'end', cell: onTurn((t) => <Seconds values={t.ttsTtfbS} />) },
  { id: 'tokens', header: m.columns.tokens, align: 'end', cell: onTurn((t) => <Tokens t={t} />) },
];

/** Turns in order, each marker (oldest first) before the first turn after it; one with no time, or after the last turn, goes last. */
function withMarkers(items: readonly TurnTiming[], context: readonly ContextEvent[]): Row[] {
  const time = (at: string | null) => (at === null ? Infinity : Date.parse(at));
  const left = context.map((c, n) => ({ context: c, n }));
  const out: Row[] = [];
  for (const turn of items) {
    while (turn.at !== null && left[0] !== undefined && time(left[0].context.at) <= time(turn.at)) out.push(...left.splice(0, 1));
    out.push({ turn });
  }
  return [...out, ...left];
}

/** The median and the slowest first-audio gap, or null when no turn has one. Exported for its test. */
export function firstAudioSummary(items: readonly TurnTiming[]): { median: number; slowest: number } | null {
  const gaps = items.flatMap((t) => (t.firstAudioS === null ? [] : [t.firstAudioS])).sort((a, b) => a - b);
  if (gaps.length === 0) return null;
  const mid = Math.floor(gaps.length / 2);
  const median = gaps.length % 2 === 1 ? gaps[mid] ?? 0 : ((gaps[mid - 1] ?? 0) + (gaps[mid] ?? 0)) / 2;
  return { median, slowest: gaps[gaps.length - 1] ?? 0 };
}

/** Per-turn timings of one call: the caller-stop to first-audio gap, its speech, model and voice split, the model input
 * tokens, and where the agent's context was compacted. Numbers only. Shown with calls.watch. */
export function TurnsPanel({ callId, live = false }: { readonly callId: string; readonly live?: boolean }) {
  const q = useCallTurns(callId, live);
  const e = q.error;
  const summary = q.data ? firstAudioSummary(q.data.items) : null;
  return (
    <Panel title={m.title} footer={<span className="xs muted">{m.footer}</span>}>
      <div data-testid="call-turns">
        {q.data ? (
          q.data.items.length === 0 ? (
            <p className="sm muted" data-testid="call-turns-empty">{m.empty}</p>
          ) : (
            <>
              <p className="sm" data-testid="call-turns-summary">
                {summary === null ? m.summaryNoAudio(q.data.items.length) : m.summary(q.data.items.length, secs(summary.median), secs(summary.slowest))}
              </p>
              <Table
                label={m.label}
                columns={columns}
                rows={withMarkers(q.data.items, q.data.context ?? [])}
                getRowId={(r) => ('turn' in r ? `turn-${String(r.turn.seq)}` : `context-${String(r.n)}`)}
                rowAttrs={(r) => ('turn' in r ? { 'data-testid': 'call-turns-row', 'data-seq': String(r.turn.seq) } : { 'data-testid': 'call-turns-context' })}
              />
            </>
          )
        ) : q.isError ? (
          isApiError(e) && e.forbidden ? (
            <ForbiddenState>{m.forbidden}</ForbiddenState>
          ) : (
            <div data-testid="call-turns-error">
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
