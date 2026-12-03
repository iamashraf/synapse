import { isApiError } from '@/api';
import { ErrorState, ForbiddenState, Panel, SkeletonRows, Table, formatClock, type Column } from '@/ui';
import { turnsMessages as m } from './turnsMessages';
import { useCallTurns, type TurnTiming } from './turnsQueries';

const secs = (s: number) => s.toFixed(2);

/** One value, or each model request's value in order; a dash when nothing was measured (never a 0). */
function Seconds({ values }: { readonly values: readonly number[] }) {
  return values.length === 0 ? <span className="muted">{m.none}</span> : <span className="mono">{values.map(secs).join(' + ')}</span>;
}

const columns: Column<TurnTiming>[] = [
  { id: 'time', header: m.columns.time, cell: (t) => <span className="mono">{t.at === null ? m.unknownTime : formatClock(t.at)}</span> },
  { id: 'endOfTurn', header: m.columns.endOfTurn, align: 'end', cell: (t) => <Seconds values={t.endOfTurnS === null ? [] : [t.endOfTurnS]} /> },
  { id: 'firstAudio', header: m.columns.firstAudio, align: 'end', cell: (t) => <Seconds values={t.firstAudioS === null ? [] : [t.firstAudioS]} /> },
  { id: 'stt', header: m.columns.stt, align: 'end', cell: (t) => <Seconds values={t.sttS} /> },
  { id: 'llm', header: m.columns.llm, align: 'end', cell: (t) => <Seconds values={t.llmTtftS} /> },
  { id: 'tts', header: m.columns.tts, align: 'end', cell: (t) => <Seconds values={t.ttsTtfbS} /> },
];

/** The median and the slowest first-audio gap, or null when no turn has one. Exported for its test. */
export function firstAudioSummary(items: readonly TurnTiming[]): { median: number; slowest: number } | null {
  const gaps = items.flatMap((t) => (t.firstAudioS === null ? [] : [t.firstAudioS])).sort((a, b) => a - b);
  if (gaps.length === 0) return null;
  const mid = Math.floor(gaps.length / 2);
  const median = gaps.length % 2 === 1 ? gaps[mid] ?? 0 : ((gaps[mid - 1] ?? 0) + (gaps[mid] ?? 0)) / 2;
  return { median, slowest: gaps[gaps.length - 1] ?? 0 };
}

/** Per-turn timings of one call: the caller-stop to first-audio gap and its speech, model and voice split. Numbers only. Shown with calls.watch. */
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
                rows={q.data.items}
                getRowId={(t) => String(t.seq)}
                rowAttrs={(t) => ({ 'data-testid': 'call-turns-row', 'data-seq': String(t.seq) })}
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
