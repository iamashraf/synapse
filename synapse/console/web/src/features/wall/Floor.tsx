import { useState, type ReactNode } from 'react';
import { isApiError } from '@/api';
import { Button, Panel, PanelErrorBoundary, Pill, Segmented, SkeletonRows, StatTile, formatDuration, href, presenceTone, useRouter } from '@/ui';
import { useFloorTeam, type FloorTeam, type FloorWindow } from './floorQueries';
import { messages } from './messages';

const f = messages.floor;
const presenceOrder = ['on_call', 'wrap_up', 'ready', 'not_ready', 'offline'] as const;
const percent = (rate: number | null) => (rate === null ? messages.none : `${String(Math.round(rate * 100))}%`);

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
      {children}
      {team.data && <PanelErrorBoundary what={f.presence.title.toLowerCase()}><Presence team={team.data} /></PanelErrorBoundary>}
    </div>
  );
}
