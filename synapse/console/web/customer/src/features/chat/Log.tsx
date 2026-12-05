import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { t } from '../../messages';
import type { Item, LivePartial, State } from '../../state/machine';
import type { From } from '../../transport/types';
import { Icon } from '../../ui/Icon';

const whoOf = (from: From) => (from === 'you' ? t('who_you') : from === 'agent' ? t('who_person') : t('who_ai'));
const kindOf = (from: From) => (from === 'you' ? 'me' : from === 'agent' ? 'agent' : 'bot');
const iconOf = (from: From) => (from === 'you' ? 'user' : from === 'agent' ? 'headset' : 'bot');

function Row({ item }: { item: Item }) {
  if (item.from === 'system') {
    return <div className={`sys ${item.text.includes('joined') ? 'human' : ''}`.trim()}><Icon name={item.text.includes('joined') ? 'headset' : 'clock'} small />{item.text}</div>;
  }
  return (
    <div className={`msg ${kindOf(item.from)}`}>
      <span className="who"><Icon name={iconOf(item.from)} small />{whoOf(item.from)}</span>
      <div className={`b ${item.secret ? 'sec' : ''}`.trim()}>{item.text}</div>
      {item.truncated ? <span className="cut"><span className="bar" aria-hidden="true" />{t('lt_stopped')}</span> : null}
    </div>
  );
}

/** A line still being spoken: a word tag, a dashed bubble edge and a caret, so it is never marked by colour alone. Text only, already masked. */
function PartialRow({ partial, paused }: { partial: LivePartial; paused: boolean }) {
  return (
    <div className={`msg ${kindOf(partial.from)} partial`} data-testid="live-partial">
      <span className="who"><Icon name={iconOf(partial.from)} small />{whoOf(partial.from)}<span className="tag">{t(paused ? 'lt_paused' : partial.from === 'you' ? 'lt_hearing' : 'lt_speaking')}</span></span>
      <div className="b">{partial.text}{partial.held ? <span className="held"> {t('lt_held')}</span> : null}{paused ? null : <span className="caret" aria-hidden="true" />}</div>
    </div>
  );
}

/**
 * The one log for the chat and the call. aria-live is off, so a screen reader never hears a line still being spoken;
 * a separate polite region reads each new final once, with its speaker.
 */
export function Log({ state }: { state: State }) {
  const log = useRef<HTMLDivElement>(null);
  const away = useRef(false);
  const top = useRef(0); // the last seen scroll position: only a move up means the reader left the end
  const seen = useRef(state.items.length);
  const [unseen, setUnseen] = useState(0);
  const [said, setSaid] = useState('');
  const paused = state.call === 'recon';
  const listening = state.speaking.you === true && !state.partials.some((p) => p.from === 'you');
  const toBottom = () => { log.current?.scrollTo({ top: log.current.scrollHeight }); top.current = log.current?.scrollTop ?? 0; };

  useEffect(() => {
    const added = state.items.length - seen.current;
    seen.current = state.items.length;
    const last = state.items.at(-1);
    if (added === 1 && last && !last.secret) setSaid(last.from === 'system' ? last.text : t('lt_said', whoOf(last.from), last.text));
    if (added > 0 && away.current) setUnseen((n) => n + added);
  }, [state.items]);
  const liveKey = `${String(state.items.length)}|${state.partials.map((p) => p.text).join('\n')}|${String(listening)}|${String(state.typing)}`;
  useLayoutEffect(() => {
    if (!away.current) toBottom();
  }, [liveKey]);
  // a form, phone or alert below the log takes its height: stay on the latest message
  useEffect(() => {
    if (!log.current || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(() => { if (!away.current) toBottom(); });
    observer.observe(log.current);
    return () => { observer.disconnect(); };
  }, []);

  return (
    <div className="lt">
      <div
        className={`log ${state.items.length === 0 && state.partials.length === 0 && !listening ? 'empty' : ''}`.trim()} role="log" aria-live="off" aria-label={t('chat_log')} tabIndex={0} ref={log}
        onScroll={(event) => {
          const el = event.currentTarget;
          // a form or phone that shrank the log leaves the end far below without anyone scrolling
          if (el.scrollHeight - el.scrollTop - el.clientHeight <= 24) { away.current = false; setUnseen(0); } else if (el.scrollTop < top.current) away.current = true;
          top.current = el.scrollTop;
        }}
      >
        {state.items.length === 0 && state.partials.length === 0 && !listening ? <p className="hint">{t('chat_empty')}</p> : null}
        {state.items.map((item) => <Row key={item.id} item={item} />)}
        {state.partials.map((p) => <PartialRow key={p.from} partial={p} paused={paused} />)}
        {listening ? <div className="listening" data-testid="live-listening"><Icon name="mic" small />{t('lt_listening')}</div> : null}
        {state.typing ? (
          <>
            <div className="typing" aria-hidden="true"><i /><i /><i /></div>
            <span className="sr">{t('s_typing')}</span>
          </>
        ) : null}
      </div>
      {unseen > 0 ? (
        <button type="button" className="btn sm jump" onClick={() => { away.current = false; setUnseen(0); toBottom(); }}>
          {t('lt_jump')} <span className="count">{unseen}</span>
        </button>
      ) : null}
      <div className="sr" aria-live="polite" aria-atomic="true" data-testid="live-said">{said}</div>
    </div>
  );
}
