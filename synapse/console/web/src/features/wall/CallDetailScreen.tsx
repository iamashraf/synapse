import { agentLabel } from '@/ui';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { isApiError, type CallDetail } from '@/api';
import { isCallLiveStale, useCallLive, useLiveState } from '@/live';
import {
  Banner,
  EmptyState,
  ExternalLink,
  ErrorState,
  ForbiddenState,
  IconButton,
  Panel,
  PanelErrorBoundary,
  IdText,
  Pill,
  SkeletonRows,
  Tabs,
  Timer,
  Transcript,
  PageHeader,
  UntrustedText,
  cx,
  formatVersion,
  isVerifiedTier,
  tierLabel,
  formatClock as clock,
  timeMs,
  useParams,
  useRouter,
  useToast,
} from '@/ui';
import { CallStory } from './CallStory';
import { ChannelPill } from './ChannelPill';
import { callLength, plain } from './story';
import { storyMessages as sm } from './storyMessages';
import { detailMessages as m, endedReasonText } from './messages';
import { wallTestIds } from './testIds';
import { useCallDetail } from './queries';
import './detail.css';

/** What app/ gives the slot: the flow, the version, the current step and the path taken. */
export interface FlowViewProps {
  readonly flow: string;
  readonly version: string;
  /** 'studio': a console-built flow, read from the studio; else a flows/ file. */
  readonly source: 'flows' | 'studio';
  readonly currentStep: string | null;
  /** Only the entries that are whole; the flow view cannot mark a step the gateway nulled. */
  readonly path: readonly { readonly step: string; readonly event: string; readonly at: string }[];
}

interface CallDetailScreenProps {
  /** app/ passes the read-only flow view here. Absent, the screen lists the steps. */
  readonly flowView?: (props: FlowViewProps) => ReactNode;
  /** app/ passes the cost panel here (features may not import each other). */
  readonly costPanel?: (callId: string) => ReactNode;
  /** app/ passes the card actions panel here; `live` is true while the call is open. */
  readonly actionsPanel?: (callId: string, live: boolean) => ReactNode;
  /** app/ passes the supervisor's listen-in and whisper panel here; it decides who sees it. */
  readonly monitorPanel?: (callId: string, ended: boolean) => ReactNode;
  /** app/ passes the "Prompts used" line here: a dt/dd pair inside the facts list, or nothing. */
  readonly promptsLine?: (callId: string) => ReactNode;
}

/** Below this width the three panels share one tab strip. */
const narrowQuery = '(max-width: 68.75rem)';
function useNarrow(): boolean {
  const [narrow, setNarrow] = useState(() => typeof window.matchMedia === 'function' && window.matchMedia(narrowQuery).matches);
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const list = window.matchMedia(narrowQuery);
    const on = () => { setNarrow(list.matches); };
    list.addEventListener('change', on);
    return () => { list.removeEventListener('change', on); };
  }, []);
  return narrow;
}

/** Only a web link is ever rendered as a link. */
const isWebUrl = (url: string | null | undefined): url is string => url != null && /^https?:\/\//.test(url);

function StatePill({ call }: { readonly call: CallDetail }) {
  if (call.state !== 'ended') return <Pill tone="live">{call.agent === null ? sm.livePill : sm.speaking(plain(agentLabel(call.agent)), call.channel === 'chat')}</Pill>;
  const length = callLength(call);
  return length === null ? null : <Pill tone="unverified" icon="phone-off">{sm.endedAfter(length)}</Pill>;
}

function Copy({ what, text }: { readonly what: string; readonly text: string }) {
  const toast = useToast();
  return (
    <IconButton
      icon="copy"
      label={m.copy(what)}
      onClick={() => {
        const failed = () => { toast.push({ tone: 'danger', title: m.copyFailed }); };
        if (typeof navigator.clipboard === 'undefined') failed();
        else navigator.clipboard.writeText(text).then(() => { toast.push({ tone: 'success', title: m.copied(what) }); }, failed);
      }}
    />
  );
}

function Trace({ label, what, value, hint }: { readonly label: string; readonly what: string; readonly value: string; readonly hint: boolean }) {
  return (
    <>
      <dt>{label}</dt>
      <dd className="row detail-trace">
        <IdText value={value} label={what} />
        <Copy what={what} text={value} />
        {hint && <span className="xs muted detail-hint">{m.traceHint}</span>}
      </dd>
    </>
  );
}

function Fact({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </>
  );
}

function Detail({ call, flowView, costPanel, actionsPanel, monitorPanel, promptsLine }: { readonly call: CallDetail } & CallDetailScreenProps) {
  const narrow = useNarrow();
  const frozen = useLiveState().status === 'reconnecting';
  const ended = call.state === 'ended';
  // The open call's own stream carries the lines still being spoken; the REST transcript stands in until its snapshot.
  const live = useCallLive(call.id, !ended);
  // An ended call has no current step: no mark in the path, none on the canvas.
  const currentStep = ended ? null : call.step;
  const currentIndex = ended || call.step === null ? -1 : call.path.map((p) => p.step).lastIndexOf(call.step);
  const started = timeMs(call.startedAt);
  const entered = timeMs(call.stepEnteredAt);
  const end = timeMs(call.endedAt) ?? entered; // an older ended row has no end time: its last step stands in

  const facts = (
    <Panel title={m.factsTitle}>
      <dl className="kv">
        <Fact label={m.facts.state}>{ended ? <Pill tone="unverified" icon="phone-off">{m.endedPill}</Pill> : <Pill tone="live">{m.live}</Pill>}</Fact>
        <Fact label={m.facts.verification}>
          {isVerifiedTier(call.tier) ? <Pill tone="verified">{tierLabel(call.tier ?? '')}</Pill> : call.tier === 'unverified' ? <Pill tone="unverified" icon="lock">{m.notVerified}</Pill> : <Pill tone="unverified" icon="info">{call.tier === null ? m.unknownTier : <UntrustedText text={call.tier} />}</Pill>}
        </Fact>
        <Fact label={m.facts.channel}><ChannelPill channel={call.channel} /></Fact>
        {call.memory != null && <Fact label={m.facts.memory}>{m.memoryLine(call.memory.facts, call.memory.openItems)}</Fact>}
        <Fact label={m.facts.line}>{call.line === null ? <span className="muted">{m.none}</span> : <UntrustedText text={call.line} />}</Fact>
        <Fact label={m.facts.flow}>{call.flow === null || call.version === null ? <span className="muted">{m.none}</span> : <span className="mono"><UntrustedText text={`${call.flow}@${formatVersion(call.version)}`} /></span>}</Fact>
        <Fact label={m.facts.step}>{currentStep === null ? <span className="muted" data-testid={wallTestIds.detailStep}>{m.none}</span> : <span className="mono" data-testid={wallTestIds.detailStep}>{currentStep}</span>}</Fact>
        <Fact label={m.facts.handledBy}>{call.agent === null ? <span className="muted">{m.noAgent}</span> : <Pill tone="ai"><UntrustedText text={agentLabel(call.agent)} /></Pill>}</Fact>
        <Fact label={call.channel === 'chat' ? m.chatLength : m.facts.time}>{started === null ? <span className="muted">{m.none}</span> : ended ? (end === null ? <span className="muted">{m.none}</span> : <Timer seconds={(end - started) / 1000} />) : <Timer since={started} frozen={frozen} />}</Fact>
        {!ended && <Fact label={m.facts.inStep}>{entered === null ? <span className="muted">{m.none}</span> : <Timer since={entered} frozen={frozen} />}</Fact>}
        {call.traceId !== null && <Trace label={m.facts.traceId} what={m.traceId} value={call.traceId} hint={call.traceRef === null} />}
        {call.traceRef !== null && <Trace label={m.facts.traceRef} what={m.traceRef} value={call.traceRef} hint />}
        {isWebUrl(call.traceUrl) && (
          <><dt>{m.facts.trace}</dt><dd><ExternalLink href={call.traceUrl}>{m.openTrace}</ExternalLink> <span className="xs muted">{m.newTab}</span></dd></>
        )}
        {call.traceId === null && call.traceRef === null && <Fact label={m.facts.trace}><span className="muted">{m.noTrace}</span></Fact>}
        {promptsLine?.(call.id)}
      </dl>
    </Panel>
  );

  const path = (
    <Panel title={m.pathTitle}>
      <p className="xs muted">{m.pathCaption}</p>
      <ol className="detail-list" aria-label={m.pathLabel}>
        {call.path.map((entry, index) => (
          <li key={`${entry.at ?? ''}-${String(index)}`} data-testid={wallTestIds.detailPathItem} aria-current={index === currentIndex ? 'step' : undefined}>
            {entry.at !== null && timeMs(entry.at) !== null && <time className="mono xs muted" dateTime={entry.at}>{clock(entry.at)}</time>}
            <span className="detail-step mono" title={entry.step ?? undefined}>{entry.step ?? m.unknownStep}</span>
            <span className="xs muted">{entry.event}</span>
            {index === currentIndex && call.agent !== null && <span className="xs"><UntrustedText text={agentLabel(call.agent)} /></span>}
          </li>
        ))}
      </ol>
    </Panel>
  );

  const flow = (
    <Panel title={m.flowTitle}>
      <p className="xs muted">{ended ? m.flowCaptionEnded : m.flowCaption}</p>
      {flowView && call.graphRef?.flow != null && call.graphRef.version != null ? (
        flowView({ flow: call.graphRef.flow, version: call.graphRef.version, source: call.graphRef.source ?? 'flows', currentStep, path: call.path.flatMap(({ step, event, at }) => (step === null || event === null || at === null ? [] : [{ step, event, at }])) })
      ) : (
        <ol className="detail-list" aria-label={m.stepsLabel}>
          {[...new Set(call.path.flatMap((p) => (p.step === null ? [] : [p.step])))].map((step) => (
            <li key={step} aria-current={step === currentStep ? 'step' : undefined} className="mono">{step}</li>
          ))}
        </ol>
      )}
    </Panel>
  );

  const transcript = (
    <Panel title={m.transcriptTitle}>
      <p className="xs muted">{m.transcriptCaption}</p>
      {live.status === 'revoked' ? (
        <p className="muted" data-testid={wallTestIds.detailRevoked}>{m.liveRevoked}</p>
      ) : (
        <Transcript turns={live.turns ?? call.transcript} partials={live.partials} callerSpeaking={live.speaking.caller === true} stale={isCallLiveStale(live)} />
      )}
    </Panel>
  );

  return (
    <>
      {ended && (
        <div data-testid={wallTestIds.detailEnded} data-reason={call.endedReason ?? ''}>
          <Banner tone="unverified" title={call.channel === 'chat' ? m.chatEnded : m.ended}>
            <span data-testid={wallTestIds.detailEndedReason}>{endedReasonText(call.endedReason, call.channel)}</span>. {m.endedBody}
          </Banner>
        </div>
      )}
      {live.status !== 'revoked' && <CallStory key={call.id} call={call} turns={live.turns ?? call.transcript} />}
      {facts}
      {narrow ? (
        <Tabs
          label={m.tabsLabel}
          tabs={[
            { id: 'transcript', label: m.transcriptTitle, content: transcript },
            { id: 'path', label: m.pathTitle, content: path },
            { id: 'flow', label: m.flowTitle, content: flow },
          ]}
        />
      ) : (
        <>
          <div className="detail-cols">
            <div className="detail-aside">{path}</div>
            {transcript}
          </div>
          {flow}
        </>
      )}
      {!ended && monitorPanel?.(call.id, ended)}
      {costPanel?.(call.id)}
      {actionsPanel?.(call.id, !ended)}
    </>
  );
}

export default function CallDetailScreen({ flowView, costPanel, actionsPanel, monitorPanel, promptsLine }: CallDetailScreenProps) {
  const { navigate } = useRouter();
  const { cid } = useParams('/wall/:cid');
  const query = useCallDetail(cid);
  const live = useLiveState();
  const error = query.error;
  const errorCode = isApiError(error) ? error.code : undefined;
  const errorText = errorCode === 'dependency_down' ? m.down : errorCode === 'not_configured' ? m.notConfigured : m.error;
  const heading = useRef<HTMLHeadingElement>(null);
  const shortId = cid.slice(0, 8);
  const line = query.data?.line ?? null;
  const startedAt = query.data?.startedAt ?? null;
  // The route changed under the user: land on the page title, not on a vanished row.
  useEffect(() => { heading.current?.focus(); }, [cid]);

  return (
    <div data-testid={wallTestIds.detail} className={cx('detail', live.status === 'reconnecting' && 'stale')}>
      <PageHeader
        title={line === null ? `${m.heading} ${shortId}` : startedAt === null || timeMs(startedAt) === null ? line : `${line}, ${clock(startedAt).slice(0, 5)}`}
        headingRef={heading}
        back={<a href="/wall" onClick={(event) => { event.preventDefault(); navigate('/wall'); }}>{m.back}</a>}
        status={<span className="row detail-trace">{query.data && <StatePill call={query.data} />}<span className="mono muted" title={cid}>{shortId}</span><Copy what={m.callId} text={cid} /></span>}
        {...(isWebUrl(query.data?.traceUrl) ? { actions: <ExternalLink href={query.data.traceUrl}>{sm.trace}</ExternalLink> } : {})}
      />
      <PanelErrorBoundary what="the call">
        {query.data ? (
          <Detail call={query.data} {...(flowView ? { flowView } : {})} {...(costPanel ? { costPanel } : {})} {...(actionsPanel ? { actionsPanel } : {})} {...(monitorPanel ? { monitorPanel } : {})} {...(promptsLine ? { promptsLine } : {})} />
        ) : query.isError ? (
          isApiError(error) && error.forbidden ? (
            <ForbiddenState>{m.forbidden}</ForbiddenState>
          ) : isApiError(error) && error.status === 404 ? (
            <EmptyState title={m.notFound.title}>{m.notFound.body}</EmptyState>
          ) : (
            <div data-testid={wallTestIds.detailError} data-code={isApiError(error) ? (error.code ?? '') : ''}>
              <ErrorState
                title={errorText.title}
                onRetry={() => { void query.refetch(); }}
                reference={isApiError(error) ? error.ref : undefined}
              >
                {errorText.body}
              </ErrorState>
            </div>
          )
        ) : (
          <SkeletonRows label={m.loading} />
        )}
      </PanelErrorBoundary>
    </div>
  );
}
