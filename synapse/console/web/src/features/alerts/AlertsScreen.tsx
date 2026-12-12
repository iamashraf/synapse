import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import {
  Banner, Button, DroppedNote, EmptyState, ErrorState, ForbiddenState, PageHeader, Pill, SkeletonRows, Timer, UntrustedText,
  Link, cx, formatClock, href, useNow, useRouter,
} from '@/ui';
import { isApiError } from '@/api';
import { useQueryClient } from '@tanstack/react-query';
import { useLiveEvents, useLiveState } from '@/live';
import { useCan } from '@/auth';
import { CoachControl } from './CoachControl';
import { messages } from './messages';
import { alertsTestIds } from './testIds';
import { isNotWired, useAlerts, type Alert } from './queries';
import './AlertsScreen.css';

const STALE_MS = 30_000;

const whereOf = (alert: Alert): string => (alert.call ? [alert.call.callerLabel, alert.call.line, alert.queue].filter((x) => x !== null).join(', ') : alert.target ? messages.target(alert.target.agent, alert.target.version, alert.target.measure) : messages.service);
/** A guard lock or a service problem interrupts; everything else waits its turn. */
const urgent = (alert: Alert): boolean => alert.kind === 'guard_lock' || alert.call === null;

function Row({ alert, resolved, receivedAt, stale, tabIndex, coach, lines, performance, onOpen }: {
  readonly alert: Alert; readonly resolved: boolean; readonly receivedAt: number; readonly stale: boolean; readonly tabIndex: number; readonly coach: boolean; readonly lines: boolean; readonly performance: boolean; readonly onOpen: () => void;
}) {
  const locked = alert.kind === 'guard_lock';
  const call = alert.call;
  const kind = messages.kinds[alert.kind] ?? messages.unknownKind;
  const detail = (alert.detailCode === null ? undefined : (messages.details as Record<string, string>)[alert.detailCode]) ?? messages.unknownDetail;
  return (
    <li className={cx('alerts-row', locked && 'locked', !call && 'service', resolved && 'resolved')} data-testid={alertsTestIds.row} data-alert-id={alert.id}>
      <div className="alerts-body">
        <div className="alerts-head">
          {locked ? <Pill tone="locked">{kind}</Pill> : <Pill tone={call ? 'warning' : 'danger'}>{kind}</Pill>}
          {resolved && <Pill tone="verified" icon="check">{messages.resolved}</Pill>}
          {call ? (
            <>
              <b><UntrustedText text={call.callerLabel} /></b>
              {call.line !== null && <span className="muted"><UntrustedText text={call.line} /></span>}
              {alert.queue !== null && <span className="muted"><UntrustedText text={messages.queueName(alert.queue)} /></span>}
              {alert.agent !== null && alert.target === null && <span className="muted"><UntrustedText text={messages.agentName(alert.agent)} /></span>}
            </>
          ) : <b>{alert.target ? messages.target(alert.target.agent, alert.target.version, alert.target.measure) : messages.service}</b>}
        </div>
        <span className="sm">{detail}{alert.count !== null && <> {messages.times(alert.count)}</>}</span>
        <span className="xs muted">
          {formatClock(alert.raisedAt)}
          {alert.waitedSeconds !== null && <> · {messages.waited} <Timer since={receivedAt - alert.waitedSeconds * 1000} frozen={stale || resolved} /></>}
        </span>
        {alert.kind === 'studio_shadowed' && lines && !resolved && <Link className="sm" to={`${href('/lines', {})}#shadowed`}>{messages.showShadowed}</Link>}
        {alert.target && performance && !resolved && <Link className="sm" to={href('/workflows/:kind/:name', { kind: 'agent', name: alert.target.agent })}>{messages.showPerformance}</Link>}
        {call && coach && !resolved && <CoachControl callId={call.id} caller={call.callerLabel} />}
      </div>
      {call && (
        <Button size="sm" tabIndex={tabIndex} aria-label={messages.openCallLabel(call.callerLabel, call.line ?? alert.queue ?? messages.unknownLine)} data-alert-open onClick={onOpen}>
          {messages.openCall}
        </Button>
      )}
    </li>
  );
}

export default function AlertsScreen() {
  const query = useAlerts();
  const live = useLiveState();
  const client = useQueryClient();
  // A raised or cleared alert asks for the list again; the 10 s poll stays as the safety net.
  useLiveEvents((event) => { if (event.type === 'alert.raised' || event.type === 'alert.cleared') void client.invalidateQueries({ queryKey: ['alerts'] }); });
  const { navigate } = useRouter();
  const can = useCan();
  const canCoach = can('calls.coach');
  const list = useRef<HTMLUListElement>(null);
  const [active, setActive] = useState(0);
  const [pinned, setPinned] = useState<readonly Alert[]>();
  const [announcement, setAnnouncement] = useState('');
  const [urgentAnnouncement, setUrgentAnnouncement] = useState('');
  const announced = useRef<Set<string> | undefined>(undefined);
  const now = useNow(5000);

  const data = query.data;
  // The list is pinned at first load; later polls only change it when Show is pressed.
  if (data && !pinned) setPinned(data.alerts);
  const shown = pinned ?? data?.alerts;
  useEffect(() => {
    if (!data) return;
    if (announced.current === undefined) {
      announced.current = new Set(data.alerts.map((a) => a.id));
      return;
    }
    const fresh = data.alerts.filter((a) => !announced.current?.has(a.id));
    fresh.forEach((a) => announced.current?.add(a.id));
    const say = (list: readonly Alert[], set: (text: string) => void) => {
      const first = list[0];
      if (!first) return;
      const kind = messages.kinds[first.kind] ?? messages.unknownKind;
      set(list.length === 1 ? messages.announce(kind, whereOf(first)) : messages.announceMany(list.length, kind, whereOf(first)));
    };
    say(fresh.filter((a) => !urgent(a)), setAnnouncement);
    say(fresh.filter(urgent), setUrgentAnnouncement);
  }, [data]);

  const latest = new Map((data?.alerts ?? []).map((a) => [a.id, a] as const));
  const shownIds = new Set(shown?.map((a) => a.id));
  const held = data?.alerts.filter((a) => !shownIds.has(a.id)).length ?? 0;
  const show = () => { if (data) { setPinned(data.alerts); setActive(0); } };
  // A service alert has no Open call button, so the roving tabindex counts only the rows that have one.
  const openable = shown?.filter((a) => a.call !== null) ?? [];

  const stale = query.dataUpdatedAt > 0 && (now - query.dataUpdatedAt > STALE_MS || live.status === 'reconnecting' || query.isError);
  const forbidden = isApiError(query.error) && query.error.forbidden;

  const onKeyDown = (event: KeyboardEvent<HTMLUListElement>) => {
    const delta = event.key === 'ArrowDown' ? 1 : event.key === 'ArrowUp' ? -1 : 0;
    // Arrow keys move between rows only from a row's Open button; the coach select keeps its own arrows.
    if (delta === 0 || (event.target instanceof HTMLElement && event.target.closest('.alerts-coach'))) return;
    const buttons = list.current?.querySelectorAll<HTMLElement>('[data-alert-open]');
    if (!buttons?.length) return;
    event.preventDefault();
    const next = Math.min(buttons.length - 1, Math.max(0, active + delta));
    setActive(next);
    buttons[next]?.focus();
  };

  const toWall = <Button variant="primary" onClick={() => { navigate(href('/wall', {})); }}>{messages.empty.action}</Button>;
  const toWallPlain = <Button onClick={() => { navigate(href('/wall', {})); }}>{messages.notWired.action}</Button>;

  let body;
  if (shown) {
    body = shown.length === 0 && held === 0 ? (
      <EmptyState title={messages.empty.title} action={toWall}>{messages.empty.body}</EmptyState>
    ) : (
      <ul className="alerts-list" aria-label={messages.listLabel} ref={list} onKeyDown={onKeyDown}>
        {shown.map((alert) => (
          <Row
            key={alert.id}
            alert={latest.get(alert.id) ?? alert}
            resolved={!latest.has(alert.id) && data?.truncated !== true} // a truncated list may just not hold it: unknown, not resolved
            receivedAt={query.dataUpdatedAt}
            stale={stale}
            tabIndex={openable.indexOf(alert) === Math.min(active, openable.length - 1) ? 0 : -1}
            coach={canCoach}
            lines={can('lines.read')}
            performance={can('studio.read')}
            onOpen={() => { if (alert.call) navigate(href('/wall/:cid', { cid: alert.call.id })); }}
          />
        ))}
      </ul>
    );
  } else if (forbidden) {
    body = <ForbiddenState>{messages.forbidden}</ForbiddenState>;
  } else if (isNotWired(query.error)) {
    body = <EmptyState title={messages.notWired.title} action={toWallPlain}>{messages.notWired.body}</EmptyState>;
  } else if (query.isError) {
    body = (
      <div data-testid={alertsTestIds.error}>
        <ErrorState title={messages.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(query.error) ? query.error.ref : undefined}>{messages.error.body}</ErrorState>
      </div>
    );
  } else {
    body = <SkeletonRows label={messages.loading} />;
  }

  return (
    <>
      <PageHeader title={messages.title}>{shown ? messages.count(shown.length) : undefined}</PageHeader>
      <div className="sr" role="status" aria-live="polite" aria-label={messages.liveUpdates}>{announcement}</div>
      <div className="sr" role="status" aria-live="assertive" aria-label={messages.urgentUpdates}>{urgentAnnouncement}</div>
      {stale && (
        <div className="alerts-banner">
          <Banner tone="warning" title={messages.stale.title} {...(query.isError ? { action: <Button size="sm" onClick={() => { void query.refetch(); }}>{messages.retry}</Button> } : {})}>
            {messages.stale.body(formatClock(query.dataUpdatedAt))}
            {isApiError(query.error) && query.error.ref !== undefined && <> {messages.errorRef(query.error.ref)}</>}
          </Banner>
        </div>
      )}
      {held > 0 && (
        <div className="alerts-new row" data-testid={alertsTestIds.newButton}>
          <Button onClick={show}>{messages.newAlerts(held)}, {messages.show}</Button>
        </div>
      )}
      {data?.truncated === true && <p className="xs muted">{messages.truncated}</p>}
      <DroppedNote count={data?.dropped} />
      {body}
    </>
  );
}
