import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { isApiError, type CallSummary } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { useLiveState } from '@/live';
import {
  Button,
  EmptyState,
  ErrorState,
  ForbiddenNotice,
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
  formatClock,
  formatDurationWords,
  formatVersion,
  href,
  stepTypeLabel,
  tierLabel,
  useRouter,
  type Column,
  type SortState,
} from '@/ui';
import { ChannelPill } from './ChannelPill';
import { timeMs } from './clock';
import { endedReasonText, messages } from './messages';
import { aiName, stepText } from './names';
import { wallTestIds } from './testIds';
import { useLineLabels, useWallCalls } from './queries';
import { useWallRows } from './useWallRows';
import './wall.css';

type Filter = keyof typeof messages.filters;
const filterOptions = (Object.keys(messages.filters) as Filter[]).map((value) => ({ value, label: messages.filters[value] }));

const dash = <span className="muted">{messages.none}</span>;

function Verification({ tier }: { readonly tier: string | null }) {
  if (tier === null) return <Pill tone="unverified" icon="info">{messages.unknownTier}</Pill>;
  if (tier === 'unverified') return <Pill tone="unverified">{tierLabel(tier)}</Pill>;
  if (tier === 'verified') return <Pill tone="verified">{tierLabel(tier)}</Pill>;
  return (
    <Pill tone="unverified" icon="info">
      <UntrustedText text={tier} />
    </Pill>
  );
}

function columns(fresh: ReadonlySet<string>, stale: boolean, label: (lineId: string) => string): readonly Column<CallSummary>[] {
  return [
    {
      id: 'call',
      header: messages.columns.call,
      cell: (call) => <span className={cx('mono', 'wall-call', fresh.has(call.id) && 'wall-fresh')} title={call.id}>{call.id}</span>,
    },
    {
      id: 'state',
      header: messages.columns.state,
      cell: (call) => (
        <span data-testid={wallTestIds.rowState} data-state={call.state} {...(call.state === 'ended' && { title: endedReasonText(call.endedReason), 'data-reason': call.endedReason ?? '' })}>
          {call.state === 'ended' ? <Pill tone="unverified" icon="phone-off">{messages.ended}</Pill> : <Pill tone="live">{messages.live}</Pill>}
        </span>
      ),
    },
    { id: 'channel', header: messages.columns.channel, cell: (call) => <ChannelPill channel={call.channel} /> },
    {
      id: 'line',
      header: messages.columns.line,
      cell: (call) => {
        if (call.line === null) return dash;
        const name = label(call.line);
        const text = call.flow === null || call.version === null ? name : `${name}, ${call.flow} ${formatVersion(call.version)}`;
        return <span title={`${call.line}${call.flow === null || call.version === null ? '' : ` (${call.flow}@${call.version})`}`}>{text}</span>;
      },
    },
    {
      id: 'step',
      header: messages.columns.step,
      cell: (call) => (
        <span title={`${call.step ?? messages.none} (${call.stepType ?? messages.none})`}>
          {/* Line, flow, step and AI names are admin-authored, so plain text (React escapes it). */}
          <span data-testid={wallTestIds.rowStep}>{call.step === null ? dash : stepText(call.step)}</span> <span className="xs muted">{call.stepType === null ? dash : stepTypeLabel(call.stepType)}</span>
        </span>
      ),
    },
    {
      id: 'agent',
      header: messages.columns.handledBy,
      cell: (call) => (call.agent === null ? dash : <span title={call.agent}><Pill tone="ai">{aiName(call.agent)}</Pill></span>),
    },
    {
      id: 'time',
      header: messages.columns.time,
      align: 'end',
      cell: (call) => {
        const started = timeMs(call.startedAt);
        const entered = timeMs(call.stepEnteredAt);
        if (started === null) return dash;
        // shortcut: the list has no end time, so an ended call shows its length up to its last step.
        if (call.state === 'ended') return entered === null ? dash : <span title={messages.endedTitle}>{formatDurationWords((entered - started) / 1000)}</span>;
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

function Forbidden() {
  const me = useMe();
  return <ForbiddenNotice what={messages.forbiddenWhat} needed={rolesFor('calls.watch')} yours={roleName(me.role)} />;
}

export default function WallScreen() {
  const query = useWallCalls();
  const live = useLiveState();
  const lineName = useLineLabels();
  const { navigate } = useRouter();
  const body = useRef<HTMLDivElement>(null);
  const [filter, setFilter] = useState<Filter>('all');
  const [selectedId, setSelectedId] = useState<string>();
  // Sorting only on the user's click; live inserts never re-sort.
  const [sort, setSort] = useState<SortState | null>(null);

  // The app shell's main area is the one vertical scroll container.
  const scroller = () => body.current?.closest<HTMLElement>('.main') ?? null;
  const isScrolled = useCallback(() => (scroller()?.scrollTop ?? 0) > 0, []);
  const { rows, heldCount, fresh, release, announcement } = useWallRows(query.data?.items, isScrolled);

  useEffect(() => {
    const main = scroller();
    if (!main || heldCount === 0) return;
    const onScroll = () => { if (main.scrollTop === 0) release(); };
    main.addEventListener('scroll', onScroll);
    return () => { main.removeEventListener('scroll', onScroll); };
  }, [heldCount, release]);

  const shown = rows?.filter((call) => filter === 'all' || call.state === filter);
  const stale = live.status === 'reconnecting';
  const errorCode = isApiError(query.error) ? query.error.code : undefined;
  const errorText = errorCode === 'dependency_down' ? messages.down : errorCode === 'not_configured' ? messages.notConfigured : messages.error;
  const lastFresh = live.lastFreshAt ?? (query.dataUpdatedAt > 0 ? query.dataUpdatedAt : undefined);

  const errorBox = (
    <div data-testid={wallTestIds.error} data-code={isApiError(query.error) ? (query.error.code ?? '') : ''}>
      <ErrorState
        title={errorText.title}
        onRetry={() => { void query.refetch(); }}
        reference={isApiError(query.error) ? query.error.ref : undefined}
      >
        {errorText.body}
      </ErrorState>
    </div>
  );
  // A refetch that fails keeps the old rows, dimmed, under the error box. It never reads as "No live calls".
  const refetchFailed = query.isError && query.data !== undefined;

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
          rows ? messages.count(rows.filter((call) => call.state === 'live').length, rows.filter((call) => call.state === 'ended').length) : undefined,
          lastFresh === undefined ? undefined : (stale ? messages.lastFresh : messages.updated)(formatClock(lastFresh)),
        ]
          .filter((part) => part !== undefined)
          .join(' · ')}
      </PageHeader>
      <div className="sr" role="status" aria-live="polite" aria-label={messages.liveUpdates}>{announcement}</div>
      <PanelErrorBoundary what="the live calls">
        <Panel title={messages.panelTitle} headingLevel={2} body="flat" footer={<span className="xs muted">{messages.hint}</span>}>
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
            <>
            {refetchFailed && errorBox}
            <Table
              label={messages.tableLabel}
              columns={columns(fresh, stale, lineName)}
              rows={shown}
              getRowId={(call) => call.id}
              rowAttrs={(call) => ({ 'data-testid': wallTestIds.row, 'data-call-id': call.id })}
              spine={(call) => (call.agent === null ? undefined : 'ai')}
              stickyFirstColumn
              {...(selectedId === undefined ? {} : { selectedId })}
              sorting={{ state: sort, onChange: setSort }}
              stale={stale || refetchFailed}
              onActivate={(call) => {
                navigate(href('/wall/:cid', { cid: call.id }));
              }}
              empty={refetchFailed ? undefined : (
                <EmptyState title={filter === 'all' || !rows?.length ? messages.empty.title : messages.empty.filtered(messages.filters[filter].toLowerCase())}>
                  {messages.empty.body}
                </EmptyState>
              )}
            />
            </>
          ) : query.isError ? (
            isApiError(query.error) && query.error.forbidden ? (
              <Forbidden />
            ) : (
              errorBox
            )
          ) : (
            <SkeletonRows label={messages.loading} />
          )}
        </div>
        </div>
        </Panel>
      </PanelErrorBoundary>
    </>
  );
}
