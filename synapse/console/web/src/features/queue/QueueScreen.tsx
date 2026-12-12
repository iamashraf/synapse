import { useEffect, useLayoutEffect, useRef, useState, type FocusEvent, type ReactNode } from 'react';
import { isApiError } from '@/api';
import {
  Badge,
  Banner,
  Button,
  EmptyState,
  ErrorState,
  ForbiddenState,
  Link,
  PageHeader,
  Panel,
  PanelErrorBoundary,
  Pill,
  SkeletonRows,
  Table,
  Timer,
  UntrustedText,
  formatDuration,
  formatClock,
  formatDurationWords,
  href,
  timeMs,
  useNow,
  useRouter,
  type Column,
  presenceTone,
  StatTile,
  type IconName,
  type Tone,
  SOUND_KEYS,
  useLocalFlag,
  useNewIdBeep,
} from '@/ui';
import { messages } from './messages';
import { DEFAULT_WAIT_LIMIT_SECONDS, POLL_MS, useLoudAlertIds, useQueueOverview, type AbandonedCall, type QueueAgent, type WaitingCaller } from './queries';
import { queueTestIds } from './testIds';
import './QueueScreen.css';

const STALE_AFTER_MS = 30_000;
const ANNOUNCE_EVERY_MS = 15_000;
const cardsLabel = (text: string) => <span className="xs muted">{text}</span>;

const presencePill: Readonly<Record<QueueAgent['presence'], { tone: Tone; icon: IconName }>> = presenceTone;

interface HeldProps<Row> {
  readonly rows: readonly Row[];
  readonly getId: (row: Row) => string;
  readonly className: string;
  readonly children: (shown: readonly Row[]) => ReactNode;
}

/**
 * A refresh never moves the row being read. While focus is inside, the rows keep the order
 * they had; new rows go last; gone rows drop out and focus moves to the row that took their place.
 */
function Held<Row>({ rows, getId, className, children }: HeldProps<Row>) {
  const root = useRef<HTMLDivElement>(null);
  const [held, setHeld] = useState<readonly string[] | null>(null);
  const index = useRef(0);
  let shown = rows;
  if (held) {
    const byId = new Map(rows.map((row) => [getId(row), row]));
    shown = [...held.flatMap((id) => byId.get(id) ?? []), ...rows.filter((row) => !held.includes(getId(row)))];
  }

  useLayoutEffect(() => {
    const table = root.current;
    if (!held || !table || document.activeElement !== document.body) return;
    const trs = table.querySelectorAll<HTMLElement>('tbody tr');
    if (trs.length === 0) setHeld(null);
    else trs[Math.min(index.current, trs.length - 1)]?.focus();
  }, [held, rows]);

  const onFocus = (event: FocusEvent<HTMLElement>) => {
    const tr = event.target.closest('tr');
    if (tr?.parentElement?.tagName !== 'TBODY') return;
    index.current = [...tr.parentElement.children].indexOf(tr);
    setHeld((current) => current ?? shown.map(getId));
  };
  const onBlur = (event: FocusEvent<HTMLElement>) => {
    if (!(event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget))) setHeld(null);
  };
  return (
    <div className={className} ref={root} onFocus={onFocus} onBlur={onBlur}>
      {children(shown)}
    </div>
  );
}

export default function QueueScreen({ endCall }: { readonly endCall?: (callId: string, label: string) => ReactNode } = {}) {
  const query = useQueueOverview();
  const [soundOn, setSoundOn] = useLocalFlag(SOUND_KEYS.alerts, false);
  const loud = useLoudAlertIds(soundOn);
  const sound = useNewIdBeep(loud.data, soundOn);
  const { navigate } = useRouter();
  const now = useNow();

  const data = query.data;
  const received = query.dataUpdatedAt;
  const age = Math.max(0, now - received);
  const pollFailed = query.isError && data !== undefined;
  const stale = data !== undefined && (pollFailed || age > STALE_AFTER_MS);

  const serverMs = data ? (timeMs(data.serverTime) ?? received) : 0;
  const limit = data?.waitLimitSeconds ?? DEFAULT_WAIT_LIMIT_SECONDS;
  /** The browser clock is not trusted: server_time plus the time passed since the answer arrived. */
  const serverAt = (clock: number) => serverMs + (stale ? age : clock - received);
  const waitedSeconds = (since: string) => Math.max(0, (serverAt(now) - (timeMs(since) ?? serverMs)) / 1000);
  const overTarget = (row: WaitingCaller) => waitedSeconds(row.since) > (row.targetSeconds ?? limit);

  const agentName = new Map((data?.agents ?? []).map((agent) => [agent.id, agent.name]));

  const count = data?.waiting.length;
  const [said, setSaid] = useState<string>();
  const lastSaid = useRef(0);
  useEffect(() => {
    if (count === undefined) return;
    const text = messages.waitingCount(count);
    if (text !== said && now - lastSaid.current >= ANNOUNCE_EVERY_MS) {
      lastSaid.current = now;
      setSaid(text);
    }
  }, [count, now, said]);

  const openCall = (callId: string | null) => {
    if (callId !== null) navigate(href('/wall/:cid', { cid: callId }));
  };
  const callLink = (callId: string | null, text: ReactNode, className?: string) =>
    callId === null ? <span className="muted">{messages.noCall}</span> : <Link to={href('/wall/:cid', { cid: callId })} className={className}>{text}</Link>;

  const waitingColumns: readonly Column<WaitingCaller>[] = [
    {
      id: 'caller',
      header: messages.columns.caller,
      cell: (row) => callLink(row.callId, <b><UntrustedText text={row.callerLabel} /></b>),
    },
    {
      id: 'state',
      header: messages.columns.state,
      cell: (row) => (
        <span className="row g1">
          {row.offeredTo === null ? (
            <Pill tone="unverified" icon="clock">{messages.queued}</Pill>
          ) : (
            <Pill tone="human" icon="headset">{messages.offered}</Pill>
          )}
          {row.offeredTo !== null && agentName.has(row.offeredTo) && (
            <span className="xs">{messages.offeredTo} <UntrustedText text={agentName.get(row.offeredTo) ?? ''} /></span>
          )}
          {overTarget(row) && <Pill tone="warning">{messages.overLimit}</Pill>}
        </span>
      ),
    },
    {
      id: 'why',
      header: messages.columns.why,
      nowrap: true,
      cell: (row) => {
        const known = messages.reasons[row.reason];
        // A mapped code is trusted copy; anything else is shown as the unknown-code fallback.
        return known ?? <>{messages.other} <UntrustedText text={row.reason} srLabel={messages.untrustedReason} /></>;
      },
    },
    { id: 'line', header: messages.columns.line, nowrap: true, cell: (row) => <UntrustedText text={row.queueName} srLabel="" /> },
    {
      id: 'waited',
      header: messages.columns.waited,
      align: 'end',
      nowrap: true,
      cell: (row) => (
        <span>
          <Timer since={timeMs(row.since) ?? serverMs} now={() => serverAt(Date.now())} frozen={stale} />
          {stale && <> {cardsLabel(messages.stale)}</>}
        </span>
      ),
    },
    { id: 'open', header: messages.columns.call, nowrap: true, cell: (row) => callLink(row.callId, messages.openCall, 'queue-open') },
    ...(endCall ? [{ id: 'end', header: messages.columns.end, nowrap: true, cell: (row: WaitingCaller) => (row.callId === null ? null : endCall(row.callId, row.callerLabel)) } satisfies Column<WaitingCaller>] : []),
  ];

  const abandonedColumns: readonly Column<AbandonedCall>[] = [
    { id: 'caller', header: messages.abandonedColumns.caller, cell: (row) => callLink(row.callId, <b><UntrustedText text={row.callerLabel} /></b>) },
    { id: 'queue', header: messages.abandonedColumns.queue, nowrap: true, cell: (row) => <UntrustedText text={row.queueName} srLabel="" /> },
    { id: 'waited', header: messages.abandonedColumns.waited, align: 'end', nowrap: true, cell: (row) => formatDurationWords(row.waitedSeconds) },
    { id: 'left', header: messages.abandonedColumns.left, nowrap: true, cell: (row) => formatClock(row.at) },
  ];

  const agentColumns: readonly Column<QueueAgent>[] = [
    { id: 'agent', header: messages.columns.agent, cell: (row) => <b><UntrustedText text={row.name} /></b> },
    {
      id: 'status',
      header: messages.columns.status,
      cell: (row) => <Pill tone={presencePill[row.presence].tone} icon={presencePill[row.presence].icon}>{messages.presence[row.presence]}</Pill>,
    },
    {
      id: 'since',
      header: messages.columns.since,
      nowrap: true,
      cell: (row) => formatDurationWords(waitedSeconds(row.since)),
    },
    { id: 'call', header: messages.columns.call, nowrap: true, cell: (row) => callLink(row.callId, messages.openCall, 'queue-open') },
    ...(endCall ? [{ id: 'end', header: messages.columns.end, nowrap: true, cell: (row: QueueAgent) => (row.callId === null ? null : endCall(row.callId, row.name)) } satisfies Column<QueueAgent>] : []),
  ];

  const longest = data?.waiting[0] ? formatDuration(waitedSeconds(data.waiting[0].since)) : messages.none;
  const stats: readonly (readonly [string, string])[] = [
    [messages.stats.waiting, data ? String(data.waiting.length) : messages.none],
    [messages.stats.longest, data ? longest : messages.none],
    [messages.stats.ready, data ? String(data.agents.filter((a) => a.presence === 'ready').length) : messages.none],
    [messages.stats.onCall, data ? String(data.agents.filter((a) => a.presence === 'on_call').length) : messages.none],
  ];

  const error = query.error;
  const notWired = isApiError(error) && (error.status === 404 || error.code === 'not_found');
  const forbidden = isApiError(error) && error.forbidden;
  const retry = () => { void query.refetch(); };
  const reference = isApiError(error) ? error.ref : undefined;

  let body: ReactNode;
  if (!data && query.isError) {
    body = forbidden ? (
      <ForbiddenState>{messages.forbidden}</ForbiddenState>
    ) : notWired ? (
      <div data-testid={queueTestIds.notWired}>
        <EmptyState title={messages.notWired.title} action={<Button size="sm" onClick={retry}>{messages.notWired.retry}</Button>}>
          {messages.notWired.body}
        </EmptyState>
      </div>
    ) : (
      <ErrorState title={messages.error.first} onRetry={retry} reference={reference}>{messages.error.firstBody}</ErrorState>
    );
  } else {
    body = (
      <>
        {pollFailed ? (
          <ErrorState title={messages.error.title} onRetry={retry} reference={reference}>{messages.error.body}</ErrorState>
        ) : (
          stale && <Banner tone="warning" title={messages.staleBanner(formatDuration(age / 1000), POLL_MS / 1000).title}>{messages.staleBanner('', POLL_MS / 1000).body}</Banner>
        )}
        <div className="queue-stats" role="group" aria-label={messages.summary}>
          {stats.map(([label, value]) => (
            <StatTile framed key={label} data-testid={queueTestIds.stat} value={value} label={label} />
          ))}
        </div>
        <div className="queue-grid">
          <Panel title={messages.waitingTitle} headingLevel={2} body="flat" actions={data && <Badge count={data.waiting.length} />}>
            {data ? (
              <Held rows={data.waiting} getId={(row) => row.id} className="queue-waiting">
                {(shown) => (
                <Table
                  label={messages.waitingTable}
                  columns={waitingColumns}
                  rows={shown}
                  getRowId={(row) => row.id}
                  rowAttrs={(row) => ({ 'data-testid': queueTestIds.waitingRow, 'data-call-id': row.callId ?? '', 'data-over-target': overTarget(row) ? 'true' : 'false' })}
                  spine={() => 'ai'}
                  stale={stale}
                  onActivate={(row) => { openCall(row.callId); }}
                  empty={<p className="queue-line">{messages.emptyWaiting}</p>}
                />
                )}
              </Held>
            ) : (
              <SkeletonRows label={messages.loading} rows={2} columns={[30, 20, 30, 10]} />
            )}
          </Panel>
          <Panel title={messages.agentsTitle} headingLevel={2} body="flat" actions={data && <Badge count={data.agents.length} />}>
            {data ? (
              <Held rows={data.agents} getId={(row) => row.id} className="queue-agents">
                {(shown) => (
                <Table
                  label={messages.agentsTable}
                  columns={agentColumns}
                  rows={shown}
                  getRowId={(row) => row.id}
                  rowAttrs={(row) => ({ 'data-testid': queueTestIds.agentRow, 'data-call-id': row.callId ?? '' })}
                  stale={stale}
                  onActivate={(row) => { openCall(row.callId); }}
                  empty={<p className="queue-line">{messages.emptyAgents}</p>}
                />
                )}
              </Held>
            ) : (
              <SkeletonRows label={messages.loading} rows={3} columns={[30, 30, 10, 10]} />
            )}
          </Panel>
          <Panel title={messages.abandonedTitle} headingLevel={2} body="flat" actions={data?.abandoned && <Badge count={data.abandoned.length} />}>
            {data ? (
              <div className="queue-abandoned">
                <Table
                  label={messages.abandonedTable}
                  columns={abandonedColumns}
                  rows={data.abandoned ?? []}
                  getRowId={(row) => row.id}
                  rowAttrs={(row) => ({ 'data-testid': queueTestIds.abandonedRow, 'data-call-id': row.callId })}
                  stale={stale}
                  onActivate={(row) => { openCall(row.callId); }}
                  empty={<p className="queue-line">{messages.emptyAbandoned}</p>}
                />
                {data.unstaffed && (data.unstaffed.nobodySignedIn > 0 || data.unstaffed.outsideHours > 0) && (
                  <p className="queue-line sm muted" data-testid={queueTestIds.unstaffed}>{messages.unstaffed(data.unstaffed.nobodySignedIn, data.unstaffed.outsideHours)}</p>
                )}
              </div>
            ) : (
              <SkeletonRows label={messages.loading} rows={2} columns={[30, 20, 10, 10]} />
            )}
          </Panel>
        </div>
      </>
    );
  }

  return (
    <div className="queue">
      <PageHeader
        title={messages.title}
        actions={
          <>
            {sound.blocked && <Button size="sm" onClick={sound.enable}>{messages.sound.off}</Button>}
            <label className="sm"><input type="checkbox" checked={soundOn} onChange={(e) => { setSoundOn(e.target.checked); if (e.target.checked) sound.enable(); }} /> {messages.sound.label}</label>
            {data && <span className="sm muted">{messages.updated(Math.floor(age / 1000))}</span>}
            <Button size="sm" onClick={retry}>{messages.refresh}</Button>
          </>
        }
      >
        {messages.subtitle}
      </PageHeader>
      <div className="sr" role="status">{said}</div>
      <PanelErrorBoundary what="the queue">{body}</PanelErrorBoundary>
    </div>
  );
}
