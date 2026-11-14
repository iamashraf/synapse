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
  /** The caller cut this line off (contract v1.6c). */
  readonly truncated?: boolean | undefined;
}

type Who = NonNullable<Turn['who']> | 'unknown';
const turnIcon: Readonly<Record<Who, IconName>> = { caller: 'user', agent: 'bot', person: 'user', other: 'info', system: 'info', unknown: 'info' };
const turnSource: Readonly<Record<Who, string>> = { caller: m.callerSaid, agent: m.agentWrote, person: m.personSaid, other: m.systemSaid, system: m.systemSaid, unknown: m.systemSaid };

export function Transcript({ turns }: { readonly turns: readonly Turn[] }) {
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
        <div className="transcript-new">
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
        className="transcript-log"
        onScroll={(event) => {
          const el = event.currentTarget;
          scrolledUp.current = el.scrollHeight - el.scrollTop - el.clientHeight > 24;
          if (!scrolledUp.current) setUnseen(0);
        }}
      >
        {turns.length === 0 ? (
          <span className="muted">{m.noTranscript}</span>
        ) : (
          <ol className="transcript-turns">
            {turns.map((turn, index) => {
              const who: Who = turn.who ?? 'unknown'; // a null speaker is shown as an Unknown system line
              return (
                <li key={`${turn.at ?? ''}-${String(index)}`} data-testid={transcriptTestIds.turn} data-who={who} className={cx('transcript-turn', who === 'agent' || who === 'person' ? 'ai' : who !== 'caller' && 'system')}>
                  <header>
                    <Icon name={turnIcon[who]} size="sm" />
                    <b>{m.who[who]}</b>
                    {turn.at !== null && timeMs(turn.at) !== null && <time className="xs muted mono" dateTime={turn.at}>{clock(turn.at)}</time>}
                    <span className="xs muted">{turnSource[who]}</span>
                  </header>
                  {turn.text === null ? <span className="muted">{m.removed}</span> : <UntrustedText text={turn.text} />}
                  {turn.truncated === true && <span className="muted" data-testid={transcriptTestIds.cut}>…<span className="sr">{m.interrupted}</span></span>}
                </li>
              );
            })}
          </ol>
        )}
      </div>
    </>
  );
}
