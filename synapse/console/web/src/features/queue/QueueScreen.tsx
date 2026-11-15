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
  formatDurationWords,
  href,
  timeMs,
  useRouter,
  type Column,
  type IconName,
  type Tone,
} from '@/ui';
import { messages } from './messages';
import { DEFAULT_WAIT_LIMIT_SECONDS, useQueueOverview, type QueueAgent, type WaitingCaller } from './queries';
import { queueTestIds } from './testIds';
import './QueueScreen.css';

const STALE_AFTER_MS = 30_000;
const ANNOUNCE_EVERY_MS = 15_000;
const cardsLabel = (text: string) => <span className="xs muted">{text}</span>;

const presencePill: Readonly<Record<QueueAgent['presence'], { tone: Tone; icon: IconName }>> = {
  ready: { tone: 'verified', icon: 'check' },
  on_call: { tone: 'live', icon: 'phone' },
  wrap_up: { tone: 'human', icon: 'file' },
  not_ready: { tone: 'warning', icon: 'pause' },
  offline: { tone: 'unverified', icon: 'minus' },
};

interface HeldProps<Row> {
  readonly rows: readonly Row[];
  readonly getId: (row: Row) => string;
  readonly className: string;
  readonly children: (shown: readonly Row[]) => ReactNode;
}

/**
 * Design principle 5: a refresh never moves the row being read. While focus is inside, the rows keep the order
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

export default function QueueScreen() {
  const query = useQueueOverview();
  const { navigate } = useRouter();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => { setNow(Date.now()); }, 1000);
    return () => { clearInterval(timer); };
  }, []);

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
            <Pill tone="ai" icon="clock">{messages.queued}</Pill>
          ) : (
            <Pill tone="human" icon="headset">{messages.offered}</Pill>
          )}
          {row.offeredTo !== null && agentName.has(row.offeredTo) && (
            <span className="xs">{messages.offeredTo} <UntrustedText text={agentName.get(row.offeredTo) ?? ''} /></span>
          )}
          {waitedSeconds(row.since) > limit && <Pill tone="warning">{messages.overLimit}</Pill>}
        </span>
      ),
    },
    {
      id: 'why',
      header: messages.columns.why,
      cell: (row) => {
        const known = messages.reasons[row.reason];
        // A mapped code is trusted copy; anything else is shown as the unknown-code fallback.
        return known ?? <>{messages.other} <UntrustedText text={row.reason} srLabel={messages.untrustedReason} /></>;
      },
    },
    { id: 'line', header: messages.columns.line, cell: (row) => <UntrustedText text={row.queueName} srLabel="" /> },
    {
      id: 'waited',
      header: messages.columns.waited,
      align: 'end',
      cell: (row) => (
        <span>
          <Timer since={timeMs(row.since) ?? serverMs} now={() => serverAt(Date.now())} frozen={stale} />
          {stale && <> {cardsLabel(messages.stale)}</>}
        </span>
      ),
    },
    { id: 'open', header: messages.columns.call, cell: (row) => callLink(row.callId, messages.openCall, 'queue-open') },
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
      cell: (row) => formatDurationWords(waitedSeconds(row.since)),
    },
    { id: 'call', header: messages.columns.call, cell: (row) => callLink(row.callId, messages.openCall, 'queue-open') },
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
          stale && <Banner tone="warning" title={messages.staleBanner(formatDuration(age / 1000)).title}>{messages.staleBanner('').body}</Banner>
        )}
        <div className="queue-stats" role="group" aria-label={messages.summary}>
          {stats.map(([label, value]) => (
            <div className="queue-stat" key={label} data-testid={queueTestIds.stat}>
              <span className="queue-stat-v">{value}</span>
              <span className="queue-stat-l">{label}</span>
            </div>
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
                  rowAttrs={(row) => ({ 'data-testid': queueTestIds.waitingRow, 'data-call-id': row.callId ?? '' })}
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
