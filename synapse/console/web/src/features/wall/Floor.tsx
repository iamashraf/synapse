import { useState, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError } from '@/api';
import { useCan } from '@/auth';
import { Button, DroppedNote, EmptyState, LOUD_ALERT_KINDS, Panel, PanelErrorBoundary, Pill, Segmented, SkeletonRows, StatTile, UntrustedText, formatDuration, href, presenceTone, SOUND_KEYS, useLocalFlag, useNewIdBeep, useRouter } from '@/ui';
import { useFloorAlerts, useFloorTeam, type FloorTeam, type FloorWindow } from './floorQueries';
import { messages } from './messages';

const f = messages.floor;
const presenceOrder = ['on_call', 'wrap_up', 'ready', 'not_ready', 'offline'] as const;
const percent = (rate: number | null) => (rate === null ? messages.none : `${String(Math.round(rate * 100))}%`);

interface Attention {
  readonly id: string;
  readonly rank: number;
  readonly tone: 'danger' | 'warning';
  readonly kind: string;
  readonly who: string | null;
  readonly line: string | null;
  readonly action: string;
  readonly to: string;
}

function oldestWait(queues: FloorTeam['queues']) {
  const waiting = queues.filter((q) => q.oldest_wait_seconds !== null);
  return waiting.sort((x, y) => (y.oldest_wait_seconds ?? 0) - y.target_seconds - ((x.oldest_wait_seconds ?? 0) - x.target_seconds))[0];
}

function Strip({ team }: { readonly team: FloorTeam }) {
  const [view, setView] = useState<'hour' | 'today'>('today');
  const w: FloorWindow | null = team.metrics[view];
  const worst = oldestWait(team.queues);
  const over = worst !== undefined && (worst.oldest_wait_seconds ?? 0) > worst.target_seconds;
  const tile = (id: string, value: string, label: string, note?: string) => (
    <StatTile framed key={id} value={value} label={label} {...(note === undefined ? {} : { change: note })} data-testid="floor-kpi" data-kpi={id} />
  );
  return (
    <Panel
      title={f.kpi.title}
      headingLevel={2}
      actions={<Segmented label={f.kpi.window} value={view} options={[{ value: 'hour', label: f.kpi.hour }, { value: 'today', label: f.kpi.today }]} onChange={setView} />}
    >
      <div className="floor-tiles">
        {tile('service_level', percent(w?.service_level ?? null), f.kpi.serviceLevel)}
        {tile('oldest', worst?.oldest_wait_seconds == null ? messages.none : formatDuration(Math.round(worst.oldest_wait_seconds)), f.kpi.oldestWait,
          worst?.oldest_wait_seconds == null ? f.kpi.nobody : `${worst.name} · ${f.kpi.target(formatDuration(worst.target_seconds))}${over ? ` · ${f.kpi.over}` : ''}`)}
        {tile('containment', percent(w?.containment_rate ?? null), f.kpi.containment)}
        {tile('escalation', percent(w?.escalation_rate ?? null), f.kpi.escalation)}
      </div>
    </Panel>
  );
}

function Attention({ team }: { readonly team: FloorTeam | undefined }) {
  const { navigate } = useRouter();
  const alerts = useFloorAlerts();
  const [soundOn] = useLocalFlag(SOUND_KEYS.alerts, false);
  const sound = useNewIdBeep(alerts.data?.alerts.filter((a) => LOUD_ALERT_KINDS.includes(a.kind)).map((a) => a.id), soundOn);
  const canApprove = useCan()('approvals.decide');
  const approvals = useQuery({ ...apiQuery(endpoints.approvals), enabled: canApprove, refetchInterval: 10_000, retry: false });
  const items: Attention[] = [
    ...(alerts.data?.alerts ?? []).map((a): Attention => (a.call_id === null ? {
      id: `alert-${a.id}`, rank: -1, tone: 'danger', kind: f.attention.kinds[a.kind] ?? f.attention.unknownKind, who: a.agent === undefined ? null : f.attention.target(a.agent, a.version ?? '', a.measure ?? ''), line: null,
      action: f.attention.openAlerts, to: href('/alerts', {}),
    } : {
      id: `alert-${a.id}`, rank: a.kind === 'guard_lock' ? -2 : 2, tone: a.kind === 'guard_lock' ? 'danger' : 'warning',
      kind: f.attention.kinds[a.kind] ?? f.attention.unknownKind, who: a.caller_label, line: a.line, action: f.attention.openCall, to: href('/wall/:cid', { cid: a.call_id }),
    })),
    ...(approvals.data?.approvals ?? []).map((a): Attention => ({
      id: `approval-${a.id}`, rank: 1, tone: 'warning', kind: f.attention.approval, who: a.callerLabel, line: a.line, action: f.attention.review, to: href('/approvals', {}),
    })),
    ...(team?.queues ?? []).filter((q) => q.oldest_wait_seconds !== null && q.oldest_wait_seconds > q.target_seconds).map((q): Attention => ({
      id: `queue-${q.id}`, rank: 3, tone: 'warning', kind: f.attention.queue(q.name), who: null, line: null, action: f.attention.openQueue, to: href('/queue', {}),
    })),
  ].sort((a, b) => a.rank - b.rank);
  const pending = (alerts.isPending && !alerts.isError) || (canApprove && approvals.isPending && !approvals.isError);
  const failed = [alerts, approvals].some((q) => q.isError && !(isApiError(q.error) && q.error.forbidden));
  return (
    <PanelErrorBoundary what={f.attention.title.toLowerCase()}>
      <Panel title={f.attention.title} headingLevel={2} body="flat" actions={sound.blocked ? <Button size="sm" onClick={sound.enable}>{f.attention.soundOff}</Button> : undefined} footer={failed ? <span className="xs muted">{f.attention.partial}</span> : undefined}>
        {pending && items.length === 0 ? <SkeletonRows label={f.attention.loading} /> : items.length === 0 ? (
          <EmptyState title={f.attention.empty.title}>{f.attention.empty.body}</EmptyState>
        ) : (
          <ul className="floor-attention" aria-label={f.attention.title}>
            {items.map((item) => (
              <li key={item.id} data-testid="floor-attention-row">
                <Pill tone={item.tone}>{item.kind}</Pill>
                <span className="floor-who">
                  {item.who !== null && <b><UntrustedText text={item.who} /></b>}
                  {item.line !== null && <span className="muted"> <UntrustedText text={item.line} /></span>}
                </span>
                <Button size="sm" aria-label={item.who === null ? item.action : `${item.action}, ${item.who}`} onClick={() => { navigate(item.to); }}>{item.action}</Button>
              </li>
            ))}
          </ul>
        )}
        <DroppedNote count={approvals.data?.dropped} />
      </Panel>
    </PanelErrorBoundary>
  );
}

function Presence({ team }: { readonly team: FloorTeam }) {
  const { navigate } = useRouter();
  return (
    <Panel title={f.presence.title} headingLevel={2} actions={<Button size="sm" onClick={() => { navigate(href('/team', {})); }}>{f.presence.open}</Button>}>
      <ul className="floor-presence" aria-label={f.presence.title}>
        {presenceOrder.map((p) => (
          <li key={p} data-testid="floor-presence">
            <StatTile framed value={team.members.filter((m) => m.presence === p).length} label={<Pill tone={presenceTone[p].tone} icon={presenceTone[p].icon}>{f.presence.labels[p]}</Pill>} />
          </li>
        ))}
      </ul>
    </Panel>
  );
}

/** The supervisor's Floor: the numbers, what needs a person, the live calls (children), and who is free. */
export function Floor({ children }: { readonly children: ReactNode }) {
  const team = useFloorTeam();
  const forbidden = isApiError(team.error) && team.error.forbidden;
  return (
    <div className="floor">
      <PanelErrorBoundary what={f.kpi.title.toLowerCase()}>
        {team.data ? <Strip team={team.data} /> : forbidden || team.isError ? <p className="sm muted" role="status">{f.teamDown}</p> : <SkeletonRows label={f.loading} />}
      </PanelErrorBoundary>
      <Attention team={team.data} />
      {children}
      {team.data && <PanelErrorBoundary what={f.presence.title.toLowerCase()}><Presence team={team.data} /></PanelErrorBoundary>}
    </div>
  );
}
