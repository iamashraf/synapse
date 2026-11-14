import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { isApiError, type CallDetail } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { useLiveState } from '@/live';
import {
  Banner,
  Button,
  EmptyState,
  ErrorState,
  ForbiddenNotice,
  Icon,
  IconButton,
  Panel,
  PageHeader,
  PanelErrorBoundary,
  Pill,
  SkeletonRows,
  Tabs,
  Timer,
  UntrustedText,
  cx,
  formatClock,
  formatDurationWords,
  formatVersion,
  tierLabel,
  useParams,
  useRouter,
  useToast,
  type IconName,
} from '@/ui';
import { timeMs } from './clock';
import { ChannelPill } from './ChannelPill';
import { detailMessages as m, endedReasonText } from './messages';
import { wallTestIds } from './testIds';
import { aiName } from './names';
import { useCallDetail, useLineLabels } from './queries';
import './detail.css';

type Turn = CallDetail['transcript'][number];

/** What app/ gives the slot: the flow, the version, the current step and the path taken. */
export interface FlowViewProps {
  readonly size?: 'compact' | 'tall';
  readonly flow: string;
  readonly version: string;
  readonly currentStep: string | null;
  /** Only the entries that are whole; the flow view cannot mark a step the gateway nulled. */
  readonly path: readonly { readonly step: string; readonly event: string; readonly at: string }[];
}

interface CallDetailScreenProps {
  /** app/ passes the read-only flow view here. Absent, the screen lists the steps. */
  readonly flowView?: (props: FlowViewProps) => ReactNode;
}

/** Below this width the three panels share one tab strip (design language 5). */
const narrowQuery = '(max-width: 1100px)';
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

function Copy({ what, text, label = false }: { readonly what: string; readonly text: string; readonly label?: boolean }) {
  const toast = useToast();
  const onClick = () => {
    const failed = () => { toast.push({ tone: 'danger', title: m.copyFailed }); };
    if (typeof navigator.clipboard === 'undefined') failed();
    else navigator.clipboard.writeText(text).then(() => { toast.push({ tone: 'success', title: m.copied(what) }); }, failed);
  };
  return label ? <Button size="sm" onClick={onClick}>{m.copy(what)}</Button> : <IconButton icon="copy" label={m.copy(what)} onClick={onClick} />;
}

type Who = NonNullable<Turn['who']> | 'unknown';
const turnIcon: Readonly<Record<Who, IconName>> = { caller: 'user', agent: 'bot', system: 'info', unknown: 'info' };
const turnSource: Readonly<Record<Who, string>> = { caller: m.callerSaid, agent: m.agentWrote, system: m.systemSaid, unknown: m.systemSaid };

function Transcript({ turns }: { readonly turns: readonly Turn[] }) {
  const log = useRef<HTMLDivElement>(null);
  const scrolledUp = useRef(false);
  const previous = useRef<number | null>(null);
  const [unseen, setUnseen] = useState(0);

  const toBottom = () => {
    const el = log.current;
    if (el) el.scrollTop = el.scrollHeight;
  };

  useLayoutEffect(() => {
    const added = previous.current === null ? 0 : turns.length - previous.current;
    const first = previous.current === null;
    previous.current = turns.length;
    if (first) toBottom();
    else if (added > 0) {
      if (scrolledUp.current) setUnseen((n) => n + added);
      else toBottom();
    }
  }, [turns.length]);

  return (
    <>
      {unseen > 0 && (
        <div className="detail-newturns">
          <Button size="sm" onClick={() => { toBottom(); scrolledUp.current = false; setUnseen(0); }}>
            {m.newTurns(unseen)}
          </Button>
        </div>
      )}
      <div
        ref={log}
        role="log"
        aria-live="off"
        aria-label={m.transcriptLabel}
        tabIndex={0}
        className="detail-log"
        onScroll={(event) => {
          const el = event.currentTarget;
          scrolledUp.current = el.scrollHeight - el.scrollTop - el.clientHeight > 24;
          if (!scrolledUp.current) setUnseen(0);
        }}
      >
        {turns.length === 0 ? (
          <span className="muted">{m.noTranscript}</span>
        ) : (
          <ol className="detail-turns">
            {turns.map((turn, index) => {
              const who: Who = turn.who ?? 'unknown'; // a null speaker is shown as an Unknown system line
              return (
                <li key={`${turn.at ?? ''}-${String(index)}`} data-testid={wallTestIds.detailTurn} data-who={who} className={cx('detail-turn', who === 'agent' ? 'ai' : who !== 'caller' && 'system')}>
                  <header>
                    <Icon name={turnIcon[who]} size="sm" />
                    <b>{m.who[who]}</b>
                    {turn.at !== null && timeMs(turn.at) !== null && <time className="xs muted mono" dateTime={turn.at}>{formatClock(turn.at)}</time>}
                    <span className="xs muted">{turnSource[who]}</span>
                  </header>
                  {turn.text === null ? <span className="muted">{m.removed}</span> : <UntrustedText text={turn.text} />}
                  {turn.truncated === true && <span className="muted" data-testid={wallTestIds.detailCut}>…<span className="sr">{m.interrupted}</span></span>}
                </li>
              );
            })}
          </ol>
        )}
      </div>
    </>
  );
}

function Fact({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function Detail({ call, flowView }: { readonly call: CallDetail } & CallDetailScreenProps) {
  const narrow = useNarrow();
  const lineName = useLineLabels();
  const frozen = useLiveState().status === 'reconnecting';
  const ended = call.state === 'ended';
  // An ended call has no current step: no mark in the path, none on the canvas.
  const currentStep = ended ? null : call.step;
  const currentIndex = ended || call.step === null ? -1 : call.path.map((p) => p.step).lastIndexOf(call.step);
  const started = timeMs(call.startedAt);
  const entered = timeMs(call.stepEnteredAt);

  const facts = (
    <dl className="kv detail-facts">
      <Fact label={m.facts.state}>{ended ? <Pill tone="unverified" icon="phone-off">{m.endedPill}</Pill> : <Pill tone="live">{m.live}</Pill>}</Fact>
      <Fact label={m.facts.verification}>
        {call.tier === 'verified' || call.tier === 'unverified' ? <Pill tone={call.tier === 'verified' ? 'verified' : 'unverified'}>{tierLabel(call.tier)}</Pill> : <Pill tone="unverified" icon="info">{call.tier === null ? m.unknownTier : <UntrustedText text={call.tier} />}</Pill>}
      </Fact>
      <Fact label={m.facts.channel}><ChannelPill channel={call.channel} /></Fact>
      <Fact label={m.facts.line}>{call.line === null ? <span className="muted">{m.none}</span> : <span title={call.line}><UntrustedText text={lineName(call.line)} /></span>}</Fact>
      <Fact label={m.facts.flow}>{call.flow === null || call.version === null ? <span className="muted">{m.none}</span> : <span title={`${call.flow}@${call.version}`}><UntrustedText text={`${call.flow} ${formatVersion(call.version)}`} /></span>}</Fact>
      <Fact label={m.facts.step}>{currentStep === null ? <span className="muted" data-testid={wallTestIds.detailStep}>{m.none}</span> : <span className="mono" data-testid={wallTestIds.detailStep}>{currentStep}</span>}</Fact>
      <Fact label={m.facts.handledBy}>{call.agent === null ? <span className="muted">{m.noAi}</span> : <span title={call.agent}><Pill tone="ai"><UntrustedText text={aiName(call.agent)} /></Pill></span>}</Fact>
      <Fact label={call.channel === 'chat' ? m.chatLength : m.facts.time}>{started === null ? <span className="muted">{m.none}</span> : ended ? (entered === null ? <span className="muted">{m.none}</span> : formatDurationWords((entered - started) / 1000)) : <Timer since={started} frozen={frozen} />}</Fact>
      {!ended && <Fact label={m.facts.inStep}>{entered === null ? <span className="muted">{m.none}</span> : <Timer since={entered} frozen={frozen} />}</Fact>}
      <Fact label={m.facts.trace}>
        {call.traceId === null && call.traceRef === null ? (
          <span className="muted">{m.noTrace}</span>
        ) : (
          <span className="row detail-trace">
            {call.traceId !== null && <Copy what={m.traceId} text={call.traceId} label />}
            {call.traceRef !== null && <Copy what={m.traceRef} text={call.traceRef} label />}
          </span>
        )}
      </Fact>
    </dl>
  );

  const path = (
    <Panel title={m.pathTitle}>
      <p className="xs muted">{m.pathCaption}</p>
      <ol className="detail-list" aria-label={m.pathLabel}>
        {call.path.map((entry, index) => (
          <li key={`${entry.at ?? ''}-${String(index)}`} data-testid={wallTestIds.detailPathItem} aria-current={index === currentIndex ? 'step' : undefined}>
            {entry.at !== null && timeMs(entry.at) !== null && <time className="mono xs muted" dateTime={entry.at}>{formatClock(entry.at)}</time>}
            <span className="detail-step mono" title={entry.step ?? undefined}>{entry.step ?? m.unknownStep}</span>
            <span className="xs muted">{entry.event}</span>
            {index === currentIndex && call.agent !== null && <span className="xs"><UntrustedText text={call.agent} /></span>}
          </li>
        ))}
      </ol>
    </Panel>
  );

  const flow = (
    <Panel title={m.flowTitle}>
      <p className="xs muted">{m.flowCaption}</p>
      {flowView && call.graphRef?.flow != null && call.graphRef.version != null ? (
        flowView({ size: 'compact', flow: call.graphRef.flow, version: call.graphRef.version, currentStep, path: call.path.flatMap(({ step, event, at }) => (step === null || event === null || at === null ? [] : [{ step, event, at }])) })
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
      <Transcript turns={call.transcript} />
    </Panel>
  );

  return (
    <>
      {ended && (
        <div data-testid={wallTestIds.detailEnded} data-reason={call.endedReason ?? ''}>
          <Banner tone="unverified" title={m.ended}>
            <span data-testid={wallTestIds.detailEndedReason}>{endedReasonText(call.endedReason)}</span>. {m.endedBody}
          </Banner>
        </div>
      )}
      {facts}
      {narrow ? (
        <Tabs
          label={m.tabsLabel}
          tabs={[
            { id: 'flow', label: m.flowTitle, content: flow },
            { id: 'path', label: m.pathTitle, content: path },
            { id: 'transcript', label: m.transcriptTitle, content: transcript },
          ]}
        />
      ) : (
        <div className="detail-cols">
          <div className="detail-aside">{flow}{path}</div>
          {transcript}
        </div>
      )}
    </>
  );
}

function Forbidden() {
  const me = useMe();
  return <ForbiddenNotice what={m.forbiddenWhat} needed={rolesFor('calls.watch')} yours={roleName(me.role)} />;
}

export default function CallDetailScreen({ flowView }: CallDetailScreenProps) {
  const { navigate } = useRouter();
  const { cid } = useParams('/wall/:cid');
  const query = useCallDetail(cid);
  const live = useLiveState();
  const error = query.error;
  const errorCode = isApiError(error) ? error.code : undefined;
  const errorText = errorCode === 'dependency_down' ? m.down : errorCode === 'not_configured' ? m.notConfigured : m.error;
  const head = useRef<HTMLDivElement>(null);
  const lineName = useLineLabels();
  const errorBox = (
    <div data-testid={wallTestIds.detailError} data-code={isApiError(error) ? (error.code ?? '') : ''}>
      <ErrorState
        title={errorText.title}
        onRetry={() => { void query.refetch(); }}
        reference={isApiError(error) ? error.ref : undefined}
      >
        {errorText.body}
      </ErrorState>
    </div>
  );
  // The route changed under the user: land on the page title, not on a vanished row.
  useEffect(() => {
    const h1 = head.current?.querySelector('h1');
    h1?.setAttribute('tabindex', '-1');
    h1?.focus();
  }, [cid]);

  const chat = query.data?.channel === 'chat';
  const pageTitle = query.data?.line == null ? (chat ? m.chatTitleNoLine : m.titleNoLine) : (chat ? m.chatTitle : m.title)(lineName(query.data.line));

  return (
    <div data-testid={wallTestIds.detail} className={cx('detail', live.status === 'reconnecting' && 'stale')}>
      <a href="/wall" onClick={(event) => { event.preventDefault(); navigate('/wall'); }}>{m.back}</a>
      <div ref={head}>
        <PageHeader title={pageTitle} />
      </div>
      <div className="row detail-head">
        <span className="xs muted mono">{cid}</span>
        <Copy what={m.callId} text={cid} />
      </div>
      <PanelErrorBoundary what="the call">
        {query.data ? (
          <>
            {query.isError && errorBox}
            <Detail call={query.data} {...(flowView ? { flowView } : {})} />
          </>
        ) : query.isError ? (
          isApiError(error) && error.forbidden ? (
            <Forbidden />
          ) : isApiError(error) && error.status === 404 ? (
            <EmptyState title={m.notFound.title}>{m.notFound.body}</EmptyState>
          ) : (
            errorBox
          )
        ) : (
          <SkeletonRows label={m.loading} />
        )}
      </PanelErrorBoundary>
    </div>
  );
}
