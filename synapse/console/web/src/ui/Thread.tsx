import { useLayoutEffect, useRef, useState } from 'react';
import { Icon } from './Icon';
import type { IconName } from './icons';
import { formatClock } from './time';
import { UntrustedText } from './UntrustedText';
import './Thread.css';

export interface ThreadMessage {
  readonly id: string;
  readonly from: 'ai' | 'you' | 'person' | 'system';
  readonly text: string;
  /** A far-side name shown before `text`, through UntrustedText. Only for `system` lines. */
  readonly name?: string;
  /** Epoch ms. */
  readonly at?: number;
  /** A message that did not go out. */
  readonly failed?: boolean;
  readonly icon?: IconName;
}

interface ThreadProps {
  readonly label: string;
  readonly messages: readonly ThreadMessage[];
  readonly typing: boolean;
  readonly labels: { readonly ai: string; readonly you: string; readonly person: string; readonly newLines: string; readonly typing: string; readonly sendAgain: string };
  readonly onRetry?: (id: string) => void;
}

const NEAR_BOTTOM = 8;

/**
 * A chat thread. Chat text is shown through UntrustedText; `system` lines are the page's own words, plain, except an optional far-side `name`.
 * Scrolled up, new lines wait behind a chip instead of moving the page.
 */
export function Thread({ label, messages, typing, labels, onRetry }: ThreadProps) {
  const log = useRef<HTMLDivElement>(null);
  const [stick, setStick] = useState(true);
  const [seen, setSeen] = useState(0);

  useLayoutEffect(() => {
    const el = log.current;
    if (stick && el) el.scrollTop = el.scrollHeight;
  }, [stick, messages.length]);

  const onScroll = () => {
    const el = log.current;
    if (!el) return;
    const atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - NEAR_BOTTOM;
    if (atBottom !== stick) {
      setStick(atBottom);
      setSeen(messages.length);
    }
  };

  const waiting = !stick && messages.length > seen;
  const jump = () => {
    const el = log.current;
    if (el) el.scrollTop = el.scrollHeight;
    setStick(true);
  };

  return (
    <div className="thread">
      <div ref={log} className="thread-log" role="log" aria-label={label} tabIndex={0} onScroll={onScroll}>
        <ul>
          {messages.map((m) =>
            m.from === 'system' ? (
              <li key={m.id} className="sys">
                {m.icon && <Icon name={m.icon} size="sm" />} <span>{m.name && <UntrustedText text={m.name} />}{m.text}</span>
                {m.at !== undefined && <> <time className="mono">{formatClock(m.at)}</time></>}
              </li>
            ) : (
              <li key={m.id} className={`bub ${m.from}${m.failed ? ' failed' : ''}`}>
                <span className="who sm">
                  {m.from === 'ai' && <Icon name="bot" size="sm" />}
                  {m.from === 'person' && <Icon name="headset" size="sm" />}
                  <b>{labels[m.from]}</b>
                  {m.at !== undefined && <time className="mono">{formatClock(m.at)}</time>}
                </span>
                <UntrustedText text={m.text} />
                {m.failed && onRetry && (
                  <button type="button" className="btn sm" onClick={() => { onRetry(m.id); }}>
                    {labels.sendAgain}
                  </button>
                )}
              </li>
            ),
          )}
        </ul>
      </div>
      {waiting && (
        <button type="button" className="btn thread-chip" onClick={jump}>
          {labels.newLines}
        </button>
      )}
      <div className="thread-typing sm" role="status">
        {typing && (
          <>
            <span className="dots" aria-hidden="true"><i /><i /><i /></span>
            {labels.typing}
          </>
        )}
      </div>
    </div>
  );
}
