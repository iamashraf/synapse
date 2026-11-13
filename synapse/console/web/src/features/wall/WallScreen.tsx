import { useCallback, useRef, useState, type KeyboardEvent } from 'react';
import { isApiError, type CallSummary } from '@/api';
import { useLiveState } from '@/live';
import {
  Button,
  EmptyState,
  ErrorState,
  ForbiddenState,
  PageHeader,
  PanelErrorBoundary,
  Pill,
  Segmented,
  SkeletonRows,
  Table,
  Timer,
  UntrustedText,
  cx,
  href,
  useRouter,
  type Column,
} from '@/ui';
import { messages } from './messages';
import { useWallCalls } from './queries';
import { useWallRows } from './useWallRows';
import './wall.css';

type Filter = keyof typeof messages.filters;
const filterOptions = (Object.keys(messages.filters) as Filter[]).map((value) => ({ value, label: messages.filters[value] }));

const clock = (epochMs: number) => new Date(epochMs).toISOString().slice(11, 19);
const dash = <span className="muted">{messages.none}</span>;

function Verification({ tier }: { readonly tier: string }) {
  if (tier === 'unverified') return <Pill tone="unverified" icon="lock">{messages.notVerified}</Pill>;
  if (tier === 'verified') return <Pill tone="verified">{messages.verified}</Pill>;
  return (
    <Pill tone="unverified" icon="info">
      <UntrustedText text={tier} />
    </Pill>
  );
}

function columns(fresh: ReadonlySet<string>): readonly Column<CallSummary>[] {
  return [
    {
      id: 'call',
      header: messages.columns.call,
      cell: (call) => (
        <span className={cx('row', 'wall-call', fresh.has(call.id) && 'wall-fresh')}>
          <span className="mono" data-call-id="">{call.id}</span>
          {call.state === 'ended' && <Pill tone="unverified" icon="phone-off">{messages.ended}</Pill>}
        </span>
      ),
    },
    { id: 'line', header: messages.columns.line, cell: (call) => <UntrustedText text={call.line} /> },
    { id: 'flow', header: messages.columns.flow, cell: (call) => <span className="mono"><UntrustedText text={`${call.flow}@${call.version}`} /></span> },
    {
      id: 'step',
      header: messages.columns.step,
      cell: (call) => (
        <>
          <UntrustedText text={call.step} /> <span className="xs muted"><UntrustedText text={call.stepType} /></span>
        </>
      ),
    },
    {
      id: 'agent',
      header: messages.columns.handledBy,
      cell: (call) => (call.agent === null ? dash : <Pill tone="ai"><UntrustedText text={call.agent} /></Pill>),
    },
    {
      id: 'time',
      header: messages.columns.time,
      align: 'end',
      cell: (call) => {
        const started = Date.parse(call.startedAt);
        const entered = Date.parse(call.stepEnteredAt);
        // shortcut: the list has no end time, so an ended call shows its length up to its last step.
        return call.state === 'ended' ? (
          <Timer seconds={(entered - started) / 1000} />
        ) : (
          <>
            <Timer since={started} /> <span className="xs muted">{messages.inStep} <Timer since={entered} /></span>
          </>
        );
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

  const scroller = () => body.current?.querySelector<HTMLElement>('[role="region"]');
  const isScrolled = useCallback(() => (scroller()?.scrollTop ?? 0) > 0, []);
  const { rows, heldCount, fresh, release, announcement } = useWallRows(query.data?.items, isScrolled);

  const shown = rows?.filter((call) => filter === 'all' || call.state === filter);
  const stale = live.status === 'reconnecting';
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
        actions={<Segmented label={messages.filterLabel} value={filter} options={filterOptions} onChange={setFilter} />}
      >
        {[
          query.data ? messages.count(query.data.items.length) : undefined,
          lastFresh === undefined ? undefined : (stale ? messages.lastFresh : messages.updated)(clock(lastFresh)),
        ]
          .filter((part) => part !== undefined)
          .join(' · ')}
      </PageHeader>
      <div className="sr" role="status" aria-live="polite" aria-label="Live call updates">{announcement}</div>
      <PanelErrorBoundary what="the live calls">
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
            const id = event.target instanceof HTMLTableRowElement ? event.target.querySelector('[data-call-id]')?.textContent : null;
            if (id) setSelectedId(id);
          }}
          onScrollCapture={(event) => {
            if (event.target instanceof HTMLElement && event.target.scrollTop === 0 && heldCount > 0) release();
          }}
        >
          {shown ? (
            <Table
              label={messages.tableLabel}
              columns={columns(fresh)}
              rows={shown}
              getRowId={(call) => call.id}
              spine={(call) => (call.state === 'live' ? 'ai' : undefined)}
              {...(selectedId === undefined ? {} : { selectedId })}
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
              <ErrorState
                title={messages.error.title}
                onRetry={() => { void query.refetch(); }}
                reference={isApiError(query.error) ? query.error.ref : undefined}
              >
                {messages.error.body}
              </ErrorState>
            )
          ) : (
            <SkeletonRows label={messages.loading} />
          )}
        </div>
      </PanelErrorBoundary>
    </>
  );
}
