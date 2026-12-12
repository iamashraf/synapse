import { useLayoutEffect, useRef, useState } from 'react';
import { Button } from './Button';
import { cx } from './cx';
import { Icon } from './Icon';
import type { IconName } from './icons';
import { formatClock as clock, timeMs } from './time';
import { transcriptMessages as m } from './transcriptMessages';
import { transcriptTestIds } from './transcriptTestIds';
import { UntrustedText } from './UntrustedText';
import './Transcript.css';

/** Structural, so ui/ needs nothing from the api layer. */
export interface Turn {
  readonly at: string | null;
  readonly who: 'caller' | 'agent' | 'system' | 'person' | 'other' | null;
  readonly text: string | null;
  /** The caller cut this line off. */
  readonly truncated?: boolean | undefined;
  /** A person line: the sign-in name of who said it. */
  readonly person?: string | null | undefined;
  /** The documents an AI line cited. Staff screens only: the customer page never gets them. */
  readonly sources?: readonly { readonly document: string | null; readonly headingPath: string | null; readonly effectiveDate?: string | null | undefined }[] | null | undefined;
}

/** A line still being spoken (live/callLive.ts). Its text is already masked by the server and is shown as text only. */
export interface PartialTurn {
  readonly who: 'caller' | 'agent' | 'person';
  readonly text: string;
  /** A tail is withheld (a number still being heard): a neutral marker stands in for it. */
  readonly held: boolean;
}

interface TranscriptProps {
  readonly turns: readonly Turn[];
  /** Live screens only: at most one per speaker, shown after the finals. */
  readonly partials?: readonly PartialTurn[] | undefined;
  /** The caller is talking and no words have come yet (batch speech-to-text). */
  readonly callerSpeaking?: boolean | undefined;
  /** The live stream is down: the log dims and in-progress lines say Paused. */
  readonly stale?: boolean | undefined;
}

type Who = NonNullable<Turn['who']> | 'unknown';
const turnIcon: Readonly<Record<Who, IconName>> = { caller: 'user', agent: 'bot', person: 'headset', other: 'info', system: 'info', unknown: 'info' };
const turnSource: Readonly<Record<Who, string>> = { caller: m.callerSaid, agent: m.agentWrote, person: m.personSaid, other: m.systemSaid, system: m.systemSaid, unknown: m.systemSaid };

export function Transcript({ turns, partials = [], callerSpeaking = false, stale = false }: TranscriptProps) {
  const log = useRef<HTMLDivElement>(null);
  const scrolledUp = useRef(false);
  const previous = useRef<number | null>(null);
  const [unseen, setUnseen] = useState(0);
  const [announced, setAnnounced] = useState('');
  const listening = callerSpeaking && !partials.some((p) => p.who === 'caller');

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
    // One new final is read out with its speaker. The first list and a reconnect's catch-up (several at once) are not.
    const last = turns.at(-1);
    if (added === 1 && last) setAnnounced(`${m.who[last.who ?? 'unknown']}: ${last.text ?? m.removed}`);
  }, [turns.length]); // eslint-disable-line react-hooks/exhaustive-deps -- only a change in the count is news

  // A growing partial keeps the log at the bottom unless the reader scrolled up. It never counts as a new turn.
  const liveKey = `${partials.map((p) => p.text).join('\n')}|${String(listening)}`;
  useLayoutEffect(() => {
    if (!scrolledUp.current) toBottom();
  }, [liveKey]);
  const lastAt = turns.findLast((t) => t.at !== null && timeMs(t.at) !== null)?.at ?? null;

  return (
    <>
      {unseen > 0 && (
        <div className="transcript-new">
          <Button size="sm" onClick={() => { toBottom(); scrolledUp.current = false; setUnseen(0); }}>
            {m.newTurns(unseen)}
          </Button>
        </div>
      )}
      {stale && <p className="xs transcript-paused"><Icon name="alert" size="sm" />{m.reconnecting(lastAt === null ? null : clock(lastAt))}</p>}
      <div className="sr" aria-live="polite" aria-atomic="true" data-testid={transcriptTestIds.announce}>{announced}</div>
      <div
        ref={log}
        role="log"
        aria-live="off"
        aria-label={m.transcriptLabel}
        tabIndex={0}
        className={cx('transcript-log', stale && 'stale')}
        onScroll={(event) => {
          const el = event.currentTarget;
          scrolledUp.current = el.scrollHeight - el.scrollTop - el.clientHeight > 24;
          if (!scrolledUp.current) setUnseen(0);
        }}
      >
        {turns.length === 0 && partials.length === 0 && !listening ? (
          <span className="muted">{m.noTranscript}</span>
        ) : (
          <ol className="transcript-turns">
            {turns.map((turn, index) => {
              const who: Who = turn.who ?? 'unknown';
              return (
                <li key={`${turn.at ?? ''}-${String(index)}`} data-testid={transcriptTestIds.turn} data-who={who} className={cx('transcript-turn', who === 'agent' ? 'ai' : who === 'person' ? 'human' : who !== 'caller' && 'system')}>
                  <header>
                    <Icon name={turnIcon[who]} size="sm" />
                    <b>{who === 'person' && turn.person ? turn.person : m.who[who]}</b>
                    {turn.at !== null && timeMs(turn.at) !== null && <time className="xs muted mono" dateTime={turn.at}>{clock(turn.at)}</time>}
                    <span className="xs muted">{turnSource[who]}</span>
                  </header>
                  {turn.text === null ? <span className="muted">{m.removed}</span> : <UntrustedText text={turn.text} />}
                  {turn.sources && turn.sources.length > 0 && (
                    <ul className="xs muted transcript-sources" aria-label={m.sources} data-testid={transcriptTestIds.sources}>
                      {turn.sources.map((s, i) => (
                        <li key={i}><UntrustedText text={[s.document, s.headingPath, s.effectiveDate].filter(Boolean).join(' · ')} srLabel="Cited document, untrusted text: " /></li>
                      ))}
                    </ul>
                  )}
                  {turn.truncated === true && <span className="xs transcript-cut" data-testid={transcriptTestIds.cut}><span className="transcript-cut-bar" aria-hidden="true" />{m.stoppedHere}</span>}
                </li>
              );
            })}
            {partials.map((partial) => (
              <li key={partial.who} data-testid={transcriptTestIds.partial} data-who={partial.who} className={cx('transcript-turn', 'partial', partial.who !== 'caller' && 'ai')}>
                <header>
                  <Icon name={turnIcon[partial.who]} size="sm" />
                  <b>{m.who[partial.who]}</b>
                  <span className="transcript-tag">{stale ? m.paused : partial.who === 'caller' ? m.hearing : m.speaking}</span>
                </header>
                <UntrustedText text={partial.text} />
                {partial.held && <span className="transcript-held"> {m.held}</span>}
                {!stale && <span className="transcript-caret" aria-hidden="true" />}
              </li>
            ))}
            {listening && (
              <li data-testid={transcriptTestIds.listening} className="transcript-turn partial transcript-listening">
                <Icon name="mic" size="sm" />
                <span>{m.callerSpeaking}</span>
              </li>
            )}
          </ol>
        )}
      </div>
    </>
  );
}
