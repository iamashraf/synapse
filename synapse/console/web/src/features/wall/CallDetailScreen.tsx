import { useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { isApiError, type CallDetail } from '@/api';
import { useLiveState } from '@/live';
import {
  Banner,
  Button,
  EmptyState,
  ErrorState,
  ForbiddenState,
  Icon,
  IconButton,
  Link,
  Panel,
  PanelErrorBoundary,
  Pill,
  SkeletonRows,
  Timer,
  UntrustedText,
  cx,
  useParams,
  useToast,
  type IconName,
} from '@/ui';
import { detailMessages as m } from './messages';
import { useCallDetail } from './queries';
import './detail.css';

type PathEntry = CallDetail['path'][number];
type Turn = CallDetail['transcript'][number];

/** What app/ gives the slot: the flow, the version, the current step and the path taken. */
export interface FlowViewProps {
  readonly flow: string;
  readonly version: string;
  readonly currentStep: string | null;
  readonly path: readonly PathEntry[];
}

interface CallDetailScreenProps {
  /** app/ passes the read-only flow view here. Absent, the screen lists the steps. */
  readonly flowView?: (props: FlowViewProps) => ReactNode;
}

const clock = (iso: string) => iso.slice(11, 19);

function Copy({ what, text }: { readonly what: string; readonly text: string }) {
  const toast = useToast();
  return (
    <IconButton
      icon="copy"
      label={m.copy(what)}
      onClick={() => {
        void navigator.clipboard.writeText(text).then(() => { toast.push({ tone: 'verified', title: m.copied(what) }); });
      }}
    />
  );
}

function Trace({ label, what, value }: { readonly label: string; readonly what: string; readonly value: string }) {
  return (
    <div className="row detail-trace">
      <span className="xs muted">{label}</span>
      <span className="mono">{value}</span>
      <Copy what={what} text={value} />
    </div>
  );
}

const turnIcon: Readonly<Record<Turn['who'], IconName>> = { caller: 'user', agent: 'bot', system: 'info' };
const turnSource: Readonly<Record<Turn['who'], string>> = { caller: m.callerSaid, agent: m.agentWrote, system: m.systemSaid };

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
            {turns.map((turn, index) => (
              <li key={`${turn.at}-${String(index)}`} className="detail-turn">
                <header>
                  <Icon name={turnIcon[turn.who]} size="sm" />
                  <b>{m.who[turn.who]}</b>
                  <time className="xs muted mono" dateTime={turn.at}>{clock(turn.at)}</time>
                  <span className="xs muted">{turnSource[turn.who]}</span>
                </header>
                <UntrustedText text={turn.text} />
              </li>
            ))}
          </ol>
        )}
      </div>
    </>
  );
}

function Detail({ call, flowView }: { readonly call: CallDetail } & CallDetailScreenProps) {
  const ended = call.state === 'ended';
  const currentIndex = call.path.map((p) => p.step).lastIndexOf(call.step);
  const started = Date.parse(call.startedAt);
  const entered = Date.parse(call.stepEnteredAt);
  return (
    <>
      {ended && <Banner tone="unverified" title={m.ended}>{m.endedBody}</Banner>}
      <div className="row detail-head">
        {call.tier === 'verified' ? <Pill tone="verified">{m.verified}</Pill> : call.tier === 'unverified' ? <Pill tone="unverified" icon="lock">{m.notVerified}</Pill> : <Pill tone="unverified" icon="info"><UntrustedText text={call.tier} /></Pill>}
        {ended ? <Pill tone="unverified" icon="phone-off">Ended</Pill> : <Pill tone="live">{m.live}</Pill>}
        <span><UntrustedText text={call.line} /></span>
        <span className="mono"><UntrustedText text={`${call.flow}@${call.version}`} /></span>
        {call.agent === null ? <span className="muted">{m.noAgent}</span> : <Pill tone="ai"><UntrustedText text={call.agent} /></Pill>}
        {ended ? <Timer seconds={(entered - started) / 1000} /> : <><Timer since={started} /> <span className="xs muted">in step <Timer since={entered} /></span></>}
      </div>
      {call.traceId === null && call.traceRef === null && <span className="muted">{m.noTrace}</span>}
      {call.traceId !== null && <Trace label="Trace id" what={m.traceId} value={call.traceId} />}
      {call.traceRef !== null && <Trace label="Trace ref" what={m.traceRef} value={call.traceRef} />}
      <div className="detail-cols">
        <div className="detail">
          <Panel title={m.pathTitle}>
            <ol className="detail-list" aria-label={m.pathLabel}>
              {call.path.map((entry, index) => (
                <li key={`${entry.at}-${String(index)}`} aria-current={index === currentIndex ? 'step' : undefined}>
                  <time className="mono xs muted" dateTime={entry.at}>{clock(entry.at)}</time>
                  <span className="detail-step mono">{entry.step}</span>
                  <span className="xs muted">{entry.event}</span>
                  {index === currentIndex && call.agent !== null && <span className="xs"><UntrustedText text={call.agent} /></span>}
                </li>
              ))}
            </ol>
          </Panel>
          <Panel title={m.flowTitle}>
            {flowView ? (
              flowView({ flow: call.graphRef.flow, version: call.graphRef.version, currentStep: call.step, path: call.path })
            ) : (
              <ol className="detail-list" aria-label={m.stepsLabel}>
                {[...new Set(call.path.map((p) => p.step))].map((step) => (
                  <li key={step} aria-current={step === call.step ? 'step' : undefined} className="mono">{step}</li>
                ))}
              </ol>
            )}
          </Panel>
        </div>
        <Panel title={m.transcriptTitle}>
          <Transcript turns={call.transcript} />
        </Panel>
      </div>
    </>
  );
}

export default function CallDetailScreen({ flowView }: CallDetailScreenProps) {
  const { cid } = useParams('/wall/:cid');
  const query = useCallDetail(cid);
  const live = useLiveState();
  const error = query.error;

  return (
    <div className={cx('detail', live.status === 'reconnecting' && 'stale')}>
      <Link to="/wall">{m.back}</Link>
      <div className="row detail-head">
        <h1 className="mono">{cid}</h1>
        <Copy what={m.callId} text={cid} />
      </div>
      <PanelErrorBoundary what="the call">
        {query.data ? (
          <Detail call={query.data} {...(flowView ? { flowView } : {})} />
        ) : query.isError ? (
          isApiError(error) && error.forbidden ? (
            <ForbiddenState>{m.forbidden}</ForbiddenState>
          ) : isApiError(error) && error.status === 404 ? (
            <EmptyState title={m.notFound.title}>{m.notFound.body}</EmptyState>
          ) : (
            <ErrorState title={m.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(error) ? error.ref : undefined}>
              {m.error.body}
            </ErrorState>
          )
        ) : (
          <SkeletonRows label={m.loading} />
        )}
      </PanelErrorBoundary>
    </div>
  );
}
