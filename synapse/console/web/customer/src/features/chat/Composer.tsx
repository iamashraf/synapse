import { useRef, type SyntheticEvent } from 'react';
import { t } from '../../messages';
import { Btn } from '../../ui/parts';
import { Icon } from '../../ui/Icon';

export function Composer({ chips, onSend }: { chips: boolean; onSend: (text: string) => Promise<boolean> }) {
  const input = useRef<HTMLInputElement>(null);
  const send = async (text: string) => {
    if (text.trim() === '') return;
    // Kept in the box until the send works, so a failed send loses nothing.
    if ((await onSend(text.trim())) && input.current?.value.trim() === text.trim()) input.current.value = '';
  };
  const submit = (e: SyntheticEvent) => {
    e.preventDefault();
    void send(input.current?.value ?? '');
  };
  return (
    <form className="comp" onSubmit={submit}>
      {chips ? (
        <div className="chips" role="group" aria-label={t('chat_topics')}>
          <Btn small onClick={() => { void send(t('t_lost')); }}>{t('t_lost_l')}</Btn>
          <Btn small onClick={() => { void send(t('t_person')); }}>{t('t_person_l')}</Btn>
        </div>
      ) : null}
      <label htmlFor="msg">{t('f_msg')}</label>
      <div className="f">
        <input ref={input} className="in" id="msg" autoComplete="off" placeholder={t('f_ph')} aria-describedby="msg-h" />
        <button type="submit" className="btn primary"><Icon name="send" />{t('f_send')}</button>
      </div>
      <span className="hint" id="msg-h">{t('f_secure_note')}</span>
    </form>
  );
}
