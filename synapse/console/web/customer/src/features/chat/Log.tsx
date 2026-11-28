import { useEffect, useRef } from 'react';
import { t } from '../../messages';
import type { Item, State } from '../../state/machine';
import { Icon } from '../../ui/Icon';

const fmtDate = (iso: string) => new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' });

function Row({ item }: { item: Item }) {
  if (item.from === 'system') {
    return <div className={`sys ${item.text.includes('joined') ? 'human' : ''}`.trim()}><Icon name={item.text.includes('joined') ? 'headset' : 'clock'} small />{item.text}</div>;
  }
  const me = item.from === 'you';
  const person = item.from === 'agent';
  const who = me ? t('who_you') : person ? t('who_person') : t('who_ai');
  return (
    <div className={`msg ${me ? 'me' : person ? 'agent' : 'bot'}`}>
      <span className="who"><Icon name={me ? 'user' : person ? 'headset' : 'bot'} small />{who}</span>
      <div className={`b ${item.secret ? 'sec' : ''}`.trim()}>{item.text}</div>
      {item.grounding?.status === 'refused_below_floor' ? <span className="nosrc">{t('g_none')}</span> : null}
      {item.grounding?.status === 'answered' && item.grounding.sources.length ? (
        <ul className="srcs" aria-label={t('g_sources')}>
          {item.grounding.sources.map((s) => (
            <li key={`${s.document}|${s.effectiveDate ?? ''}`} title={s.headings.join('\n')}>{s.document}{s.effectiveDate ? `, ${t('g_eff', fmtDate(s.effectiveDate))}` : ''}<span className="sr">{t('g_sections', s.headings.join('; '))}</span></li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/** The chat log. aria-live=polite, so a screen reader hears new messages without losing its place. */
export function Log({ state }: { state: State }) {
  const log = useRef<HTMLDivElement>(null);
  useEffect(() => {
    log.current?.scrollTo({ top: log.current.scrollHeight });
  }, [state.items.length, state.typing]);
  return (
    <div className={`log ${state.items.length === 0 ? 'empty' : ''}`.trim()} role="log" aria-live="polite" aria-label={t('chat_log')} tabIndex={0} ref={log}>
      {state.items.length === 0 ? <p className="hint">{t('chat_empty')}</p> : null}
      {state.items.map((item) => <Row key={item.id} item={item} />)}
      {state.typing ? (
        <>
          <div className="typing" aria-hidden="true"><i /><i /><i /></div>
          <span className="sr">{t('s_typing')}</span>
        </>
      ) : null}
    </div>
  );
}
