import { useCallback, useEffect, useRef, useState } from 'react';
import { isApiError, type CallSummary } from '@/api';
import { useLiveState } from '@/live';
import {
  Badge,
  Button,
  DroppedNote,
  EmptyState,
  ErrorState,
  ForbiddenState,
  Icon,
  Link,
  PageHeader,
  Panel,
  PanelErrorBoundary,
  Pill,
  Segmented,
  Select,
  SkeletonRows,
  StatTile,
  Timer,
  cx,
  formatClock as clock,
  timeMs,
  href,
} from '@/ui';
import { Floor } from './Floor';
import { endedReasonText, messages } from './messages';
import { attentionText, did, gist, grouped, matches, moodLevel, raised, totals, trend, type StateFilter, type WallRow } from './overview';
import { wallTestIds } from './testIds';
import { agentName } from './words';
import { useWallCalls } from './queries';
import { useWallRows } from './useWallRows';
import './wall.css';

const m = messages.overview;
const stateOptions = (Object.keys(m.states) as StateFilter[]).map((value) => ({ value, label: m.states[value] }));
const SEGMENTS_MAX = 5; // more lines than this: a list, so the bar never scrolls sideways
const SPARK_W = 88, SPARK_H = 24;

/** One value per judged caller line, calm low, angry high; the newest is the dot. */
function Spark({ mood }: { readonly mood: readonly string[] }) {
  const x = (i: number) => (mood.length === 1 ? SPARK_W - 6 : 6 + (i * (SPARK_W - 12)) / (mood.length - 1));
  const y = (v: string) => 4 + moodLevel(v) * 8;
  const last = mood.at(-1) ?? 'calm';
  return (
    <svg className="wall-spark" viewBox={`0 0 ${String(SPARK_W)} ${String(SPARK_H)}`} aria-hidden="true">
      <polyline points={mood.map((v, i) => `${String(x(i))},${String(y(v))}`).join(' ')} />
      <circle cx={SPARK_W - 6} cy={y(last)} r="3.5" />
    </svg>
  );
}

function Length({ call, stale }: { readonly call: CallSummary; readonly stale: boolean }) {
  const started = timeMs(call.startedAt);
  const end = timeMs(call.endedAt) ?? timeMs(call.stepEnteredAt);
  if (started === null) return null;
  if (call.state === 'ended') return end === null ? null : <span title={messages.endedTitle}><Timer seconds={(end - started) / 1000} /></span>;
  return <Timer since={started} frozen={stale} />;
}

function Row({ call, row, fresh, stale }: { readonly call: CallSummary; readonly row: WallRow | null; readonly fresh: boolean; readonly stale: boolean }) {
  const live = call.state === 'live';
  const why = row === null ? null : attentionText(row);
  const mood = row === null ? null : trend(row.mood, live);
  const found = row === null ? [] : raised(row);
  const acts = row === null ? [] : did(row);
  const agents = row?.agents ?? (call.agent === null ? [] : [call.agent]);
  const started = timeMs(call.startedAt);
  return (
    <li>
      <Link
        to={href('/wall/:cid', { cid: call.id })}
        current={false}
        className={cx('wall-row', why !== null && 'wall-att', why !== null && (row?.attention[0] === 'flag' ? 'tone-warning' : 'tone-danger'), fresh && 'wall-fresh')}
        data-testid={wallTestIds.row}
        data-call-id={call.id}
      >
        <div className="wall-what">
          <div className="wall-who">
            <span data-testid={wallTestIds.rowState} data-state={call.state} {...(!live && { title: endedReasonText(call.endedReason, call.channel), 'data-reason': call.endedReason ?? '' })}>
              {live ? <Pill tone="live" icon={call.channel === 'chat' ? 'message' : 'phone'}>{m.live} · <Length call={call} stale={stale} /></Pill>
                : <Pill tone="unverified" icon="phone-off">{m.ended} · <Length call={call} stale={stale} /></Pill>}
            </span>
            <b>{call.line ?? messages.none}</b>
            {started !== null && <span className="xs muted">{clock(started).slice(0, 5)}</span>}
          </div>
          <p className="wall-gist" {...(row !== null && { title: gist(call, row) })}>
            {why !== null && <strong>{why} </strong>}
            {row === null ? <span className="mono">{call.id.slice(0, 8)}</span> : gist(call, row)}
          </p>
        </div>
        <div className="wall-cell" data-l={m.head.agents[0]}>
          {agents.length === 0 && !row?.person ? <span className="wall-quiet">{m.noAgents}</span> : agents.map((a, i) => (
            <span key={`${a}-${String(i)}`} className="wall-chain">
              {i > 0 && <Icon name="arrow-right" size="sm" />}
              <span className={cx(live && !row?.person && i === agents.length - 1 && 'wall-speaking')}><Pill tone="ai">{agentName(a)}</Pill></span>
            </span>
          ))}
          {row?.person === true && (
            <span className="wall-chain">
              {agents.length > 0 && <Icon name="arrow-right" size="sm" />}
              <span className={cx(live && 'wall-speaking')}><Pill tone="human" icon="user">{m.colleague}</Pill></span>
            </span>
          )}
        </div>
        {row === null ? <div className="wall-cell wall-hidden" data-l={m.head.watchers[0]}><span className="wall-quiet">{m.hidden}</span></div> : (
          <>
            <div className={cx('wall-cell wall-mood', mood !== null && `tone-${mood.tone}`)} data-l={m.head.mood[0]}>
              {mood === null ? <span className="wall-quiet">{m.noMood}</span> : <><Spark mood={row.mood} />{mood.text}</>}
            </div>
            <div className="wall-cell" data-l={m.head.watchers[0]}>
              {found.length === 0 ? <span className="wall-quiet"><Icon name="check" size="sm" />{m.allFine}</span>
                : found.map((f) => <Pill key={f.text} tone={f.tone} icon={f.icon}>{f.text}</Pill>)}
            </div>
            <div className="wall-cell" data-l={m.head.did[0]}>
              {acts.length === 0 ? <span className="wall-quiet">{m.nothingNeeded}</span>
                : acts.map((a) => <Pill key={a.text} tone={a.tone} icon={a.icon} emphasis="solid">{a.text}</Pill>)}
            </div>
            <div className={cx('wall-cell wall-score', row.score !== null && row.score <= 3 && 'tone-warning')} data-l={m.head.score[0]}>
              {row.score !== null ? <><b>{row.score}</b><span className="muted">{m.outOf}</span>{row.score <= 3 && <span className="sr">{m.lowScore}</span>}</>
                : <span className="wall-quiet">{live ? m.afterCall : m.noScore}</span>}
            </div>
          </>
        )}
        <span className="wall-go"><Icon name="chevron-right" size="sm" /></span>
      </Link>
    </li>
  );
}

export default function WallScreen() {
  const query = useWallCalls();
  const live = useLiveState();
  const body = useRef<HTMLDivElement>(null);
  const [show, setShow] = useState<StateFilter>('all');
  const [line, setLine] = useState('all');

  // The app shell's main area is the one vertical scroll container.
  const scroller = () => body.current?.closest<HTMLElement>('.main') ?? null;
  // Scrolled into the list, not just down the page: on the Floor the panels above the wall scroll the page too.
  const isScrolled = useCallback(() => {
    const main = scroller(), wall = body.current;
    return main !== null && wall !== null && wall.getBoundingClientRect().top < main.getBoundingClientRect().top;
  }, []);
  const { rows, heldCount, fresh, release, announcement } = useWallRows(query.data?.items, isScrolled);

  useEffect(() => {
    const main = scroller();
    if (!main || heldCount === 0) return;
    const onScroll = () => { if (!isScrolled()) release(); };
    main.addEventListener('scroll', onScroll);
    return () => { main.removeEventListener('scroll', onScroll); };
  }, [heldCount, release, isScrolled]);

  const lines = [...new Set((rows ?? []).flatMap((c) => (c.line === null ? [] : [c.line])))].sort();
  const lineOptions = [{ value: 'all', label: m.allLines }, ...lines.map((l) => ({ value: l, label: l }))];
  const shown = rows?.filter((call) => matches(call, show, line));
  const groups = shown === undefined ? null : grouped(shown);
  const sums = rows === undefined ? null : totals(rows);
  const watched = rows?.some((c) => c.overview != null) ?? false;
  const stale = live.status === 'reconnecting';
  const errorCode = isApiError(query.error) ? query.error.code : undefined;
  const errorText = errorCode === 'dependency_down' ? messages.down : errorCode === 'not_configured' ? messages.notConfigured : messages.error;
  const lastFresh = live.lastFreshAt ?? (query.dataUpdatedAt > 0 ? query.dataUpdatedAt : undefined);

  const jumpToNew = () => {
    release();
    const top = scroller();
    if (top) top.scrollTop = 0;
  };

  const group = (title: string, label: string, note: string, list: readonly CallSummary[], attention: boolean) => list.length > 0 && (
    <section className="wall-group" aria-label={label}>
      <h3 className={cx('wall-group-head', attention && 'tone-danger')}>
        {attention && <Icon name="flag" size="sm" />}{title} <span>{note}</span>
      </h3>
      <ul className="wall-list">
        {list.map((call) => <Row key={call.id} call={call} row={call.overview ?? null} fresh={fresh.has(call.id)} stale={stale} />)}
      </ul>
    </section>
  );

  return (
    <>
      <PageHeader title={messages.title}>
        {[
          query.data ? messages.count(query.data.items.length) : undefined,
          lastFresh === undefined ? undefined : (stale ? messages.lastFresh : messages.updated)(clock(lastFresh)),
        ]
          .filter((part) => part !== undefined)
          .join(' · ')}
      </PageHeader>
      <div className="sr" role="status" aria-live="polite" aria-label={messages.liveUpdates}>{announcement}</div>
      <Floor>
      <PanelErrorBoundary what="the live calls">
        <Panel title={messages.panelTitle} headingLevel={2} body="flat" actions={shown ? <Badge count={shown.length} /> : undefined}>
        {rows && sums && (
          <div className="wall-top">
            <p className="sm muted">{m.intro}</p>
            {watched && (
              <section className="wall-totals" aria-label={m.totals}>
                <StatTile framed className="tone-live" value={sums.live} label={m.total.live} />
                <StatTile framed className="tone-danger" value={sums.attention} label={m.total.attention} />
                <StatTile framed value={sums.handovers} label={m.total.handovers} />
                <StatTile framed className="tone-warning" value={sums.coach} label={m.total.coach} />
                <StatTile framed className="tone-ai" value={sums.average === null ? messages.none : `${sums.average.toFixed(1)} ${m.outOf}`}
                  label={sums.average === null ? m.total.noScore : m.total.score(sums.scored)} {...(sums.average === null && { nilLabel: m.noScore })} />
              </section>
            )}
            <div className="wall-bar">
              <div className="wall-filter"><span id="wall-show">{m.showLabel}</span>
                <Segmented label={m.showLabel} value={show} options={watched ? stateOptions : stateOptions.filter((o) => o.value !== 'attention')} onChange={setShow} />
              </div>
              <div className="wall-filter"><span id="wall-line">{m.lineLabel}</span>
                {lineOptions.length <= SEGMENTS_MAX
                  ? <Segmented label={m.lineLabel} value={line} options={lineOptions} onChange={setLine} />
                  : <Select aria-label={m.lineLabel} value={line} options={lineOptions} onValueChange={setLine} />}
              </div>
              <span className="sm muted">{m.shown(shown?.length ?? 0, rows.length)}</span>
            </div>
          </div>
        )}
        <div className="wall-wrap">
        {heldCount > 0 && (
          <div className="wall-chip">
            <Button size="sm" aria-label={messages.newChipLabel(heldCount)} onClick={jumpToNew}>
              {messages.newChip(heldCount)}
            </Button>
          </div>
        )}
        <div className={cx('wall', stale && 'stale')} ref={body} aria-label={messages.tableLabel} role="region">
          {groups ? (
            shown?.length === 0 ? (
              rows?.length ? <EmptyState title={m.empty.title}>{m.empty.body}</EmptyState> : <EmptyState title={messages.empty.title}>{messages.empty.body}</EmptyState>
            ) : (
              <>
                <div className="wall-head" aria-hidden="true">
                  {Object.values(m.head).map(([name, note]) => <div key={name}><b>{name}</b>{note}</div>)}
                  <span />
                </div>
                {group(m.groups.attention, m.groups.attentionLabel, String(groups.attention.length), groups.attention, true)}
                {group(m.groups.fine, m.groups.fineLabel, `${String(groups.fine.length)} · ${m.groups.order}`, groups.fine, false)}
              </>
            )
          ) : query.isError ? (
            isApiError(query.error) && query.error.forbidden ? (
              <ForbiddenState>{messages.forbidden}</ForbiddenState>
            ) : (
              <div data-testid={wallTestIds.error} data-code={isApiError(query.error) ? (query.error.code ?? '') : ''}>
                <ErrorState
                  title={errorText.title}
                  onRetry={() => { void query.refetch(); }}
                  reference={isApiError(query.error) ? query.error.ref : undefined}
                >
                  {errorText.body}
                </ErrorState>
              </div>
            )
          ) : (
            <SkeletonRows label={messages.loading} />
          )}
        </div>
        </div>
        <DroppedNote count={query.data?.dropped} />
        </Panel>
      </PanelErrorBoundary>
      </Floor>
    </>
  );
}
