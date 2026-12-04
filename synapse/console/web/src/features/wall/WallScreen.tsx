import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { isApiError, type CallSummary } from '@/api';
import { useLiveState } from '@/live';
import {
  Badge,
  Button,
  DroppedNote,
  EmptyState,
  ErrorState,
  ForbiddenState,
  PageHeader,
  Panel,
  PanelErrorBoundary,
  Pill,
  Segmented,
  SkeletonRows,
  Table,
  Timer,
  UntrustedText,
  cx,
  isVerifiedTier,
  tierLabel,
  formatClock as clock,
  timeMs,
  href,
  useRouter,
  type Column,
  type SortState,
} from '@/ui';
import { ChannelPill } from './ChannelPill';
import { Floor } from './Floor';
import { endedReasonText, messages } from './messages';
import { wallTestIds } from './testIds';
import { useWallCalls } from './queries';
import { useWallRows } from './useWallRows';
import './wall.css';

type Filter = keyof typeof messages.filters;
const filterOptions = (Object.keys(messages.filters) as Filter[]).map((value) => ({ value, label: messages.filters[value] }));

const dash = <span className="muted">{messages.none}</span>;

function Verification({ tier }: { readonly tier: string | null }) {
  if (tier === null) return <Pill tone="unverified" icon="info">{messages.unknownTier}</Pill>;
  if (tier === 'unverified') return <Pill tone="unverified" icon="lock">{messages.notVerified}</Pill>;
  if (isVerifiedTier(tier)) return <Pill tone="verified">{tierLabel(tier)}</Pill>;
  return (
    <Pill tone="unverified" icon="info">
      <UntrustedText text={tier} />
    </Pill>
  );
}

function columns(fresh: ReadonlySet<string>, stale: boolean): readonly Column<CallSummary>[] {
  return [
    {
      id: 'call',
      header: messages.columns.call,
      cell: (call) => (
        <span className={cx('row', 'wall-call', fresh.has(call.id) && 'wall-fresh')}>
          <span className="mono wall-long trunc" title={call.id}>{call.id}</span>
          <span data-testid={wallTestIds.rowState} data-state={call.state} {...(call.state === 'ended' && { title: endedReasonText(call.endedReason, call.channel), 'data-reason': call.endedReason ?? '' })}>
            {call.state === 'ended' && <Pill tone="unverified" icon="phone-off">{messages.ended}</Pill>}
          </span>
        </span>
      ),
    },
    { id: 'channel', header: messages.columns.channel, cell: (call) => <ChannelPill channel={call.channel} /> },
    { id: 'line', header: messages.columns.line, cell: (call) => (call.line === null ? dash : <span title={call.line}>{call.line}</span>) },
    { id: 'flow', header: messages.columns.flow, cell: (call) => (call.flow === null || call.version === null ? dash : <span className="mono wall-long trunc" title={`${call.flow}@${call.version}`}>{`${call.flow}@${call.version}`}</span>) },
    {
      id: 'step',
      header: messages.columns.step,
      cell: (call) => (
        <span title={`${call.step ?? messages.none} (${call.stepType ?? messages.none})`}>
          {/* Line, flow, step and agent names are admin-authored, so plain text (React escapes it). */}
          <span data-testid={wallTestIds.rowStep}>{call.step ?? dash}</span> <span className="xs muted">{call.stepType ?? dash}</span>
        </span>
      ),
    },
    {
      id: 'agent',
      header: messages.columns.handledBy,
      cell: (call) => (call.agent === null ? dash : <span className="wall-agent" title={call.agent}><Pill tone="ai"><span className="trunc">{call.agent}</span></Pill></span>),
    },
    {
      id: 'time',
      header: messages.columns.time,
      align: 'end',
      cell: (call) => {
        const started = timeMs(call.startedAt);
        const end = timeMs(call.endedAt) ?? timeMs(call.stepEnteredAt);
        if (started === null) return dash;
        // shortcut: the list has no end time; a call.ended event brings one, else an ended call shows its length up to its last step.
        if (call.state === 'ended') return end === null ? dash : <span title={messages.endedTitle}><Timer seconds={(end - started) / 1000} /></span>;
        return <Timer since={started} frozen={stale} />;
      },
    },
    {
      id: 'inStep',
      header: messages.columns.inStep,
      align: 'end',
      sortValue: (call) => (call.state === 'ended' ? -1 : (timeMs(call.stepEnteredAt) ?? -1)),
      cell: (call) => {
        const entered = timeMs(call.stepEnteredAt);
        return call.state === 'ended' || entered === null ? dash : <span className="mono" title={messages.inStepTitle}><Timer since={entered} frozen={stale} /></span>;
      },
    },
    { id: 'tier', header: messages.columns.verification, cell: (call) => <Verification tier={call.tier} /> },
  ];
}

export default function WallScreen() {
  const query = useWallCalls();
  const live = useLiveState();
  const { navigate } = useRouter();
  const body = useRef<HTMLDivElement>(null);
  const [filter, setFilter] = useState<Filter>('all');
  const [selectedId, setSelectedId] = useState<string>();
  // Sorting only on the user's click; live inserts never re-sort.
  const [sort, setSort] = useState<SortState | null>(null);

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

  const shown = rows?.filter((call) => filter === 'all' || call.state === filter);
  const stale = live.status === 'reconnecting';
  const errorCode = isApiError(query.error) ? query.error.code : undefined;
  const errorText = errorCode === 'dependency_down' ? messages.down : errorCode === 'not_configured' ? messages.notConfigured : messages.error;
  const lastFresh = live.lastFreshAt ?? (query.dataUpdatedAt > 0 ? query.dataUpdatedAt : undefined);

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if ((event.key !== 'Home' && event.key !== 'End') || !(event.target instanceof HTMLTableRowElement)) return;
    const all = body.current?.querySelectorAll<HTMLElement>('tbody tr') ?? [];
    event.preventDefault();
    (event.key === 'Home' ? all[0] : all[all.length - 1])?.focus();
  };

  const jumpToNew = () => {
    release();
    const top = scroller();
    if (top) top.scrollTop = 0;
  };

  return (
    <>
      <PageHeader
        title={messages.title}
        actions={query.data ? <Segmented label={messages.filterLabel} value={filter} options={filterOptions} onChange={setFilter} /> : undefined}
      >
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
        <Panel title={messages.panelTitle} headingLevel={2} body="flat" actions={shown ? <Badge count={shown.length} /> : undefined} footer={<span className="xs muted">{messages.hint}</span>}>
        <div className="wall-wrap">
        {heldCount > 0 && (
          <div className="wall-chip">
            <Button size="sm" aria-label={messages.newChipLabel(heldCount)} onClick={jumpToNew}>
              {messages.newChip(heldCount)}
            </Button>
          </div>
        )}
        <div
          className="wall"
          ref={body}
          onKeyDown={onKeyDown}
          onFocus={(event) => {
            const id = event.target instanceof HTMLTableRowElement ? event.target.dataset['callId'] : null;
            if (id) setSelectedId(id);
          }}
        >
          {shown ? (
            <Table
              label={messages.tableLabel}
              columns={columns(fresh, stale)}
              rows={shown}
              getRowId={(call) => call.id}
              rowAttrs={(call) => ({ 'data-testid': wallTestIds.row, 'data-call-id': call.id })}
              spine={(call) => (call.state === 'live' ? 'ai' : undefined)}
              {...(selectedId === undefined ? {} : { selectedId })}
              sorting={{ state: sort, onChange: setSort }}
              stale={stale}
              onActivate={(call) => {
                navigate(href('/wall/:cid', { cid: call.id }));
              }}
              empty={
                <EmptyState title={filter === 'all' || !rows?.length ? messages.empty.title : messages.empty.filtered(messages.filters[filter].toLowerCase())}>
                  {messages.empty.body}
                </EmptyState>
              }
            />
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
