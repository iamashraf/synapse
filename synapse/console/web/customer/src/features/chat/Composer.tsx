import { useEffect, useRef, useState, type SyntheticEvent } from 'react';
import { t } from '../../messages';
import { Btn } from '../../ui/parts';
import { useMagnet } from '../../ui/motion/pointerFx';
import { ProgressButton, type Phase } from '../../ui/motion/ProgressButton';

const ORDER = ['sending', 'delivered', 'answered'] as const;
/** How long Delivered or Answered stays on the button before it goes back to Send. */
const SHOW_MS = 4000;

/** `replies` counts the assistant and agent lines so far. When it rises after a send the bar fills its last segment; any reply counts, not only one to this message. */
export function Composer({ chips, replies, onSend }: { chips: boolean; replies: number; onSend: (text: string) => Promise<boolean> }) {
  const input = useRef<HTMLInputElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const [sent, setSent] = useState<{ phase: Phase; at: number }>({ phase: 'idle', at: 0 });
  const phase: Phase = sent.phase === 'delivered' && replies > sent.at ? 'answered' : sent.phase;
  useMagnet(button);
  useEffect(() => {
    if (phase !== 'delivered' && phase !== 'answered') return undefined;
    const id = setTimeout(() => { setSent({ phase: 'idle', at: replies }); }, SHOW_MS);
    return () => { clearTimeout(id); };
  }, [phase, replies]);
  const send = async (text: string) => {
    if (text.trim() === '') return;
    setSent({ phase: 'sending', at: replies });
    // Kept in the box until the send works, so a failed send loses nothing.
    const ok = await onSend(text.trim());
    if (ok && input.current?.value.trim() === text.trim()) input.current.value = '';
    setSent({ phase: ok ? 'delivered' : 'idle', at: replies });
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
        <ProgressButton ref={button} phase={phase} order={ORDER} icon="send" label={t('f_send')} stages={{ sending: t('f_sending'), delivered: t('f_sent_stage') }} />
      </div>
      <span className="hint" id="msg-h">{t('f_secure_note')}</span>
    </form>
  );
}
