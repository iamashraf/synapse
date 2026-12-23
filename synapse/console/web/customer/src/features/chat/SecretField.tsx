import { useEffect, useRef, useState, type SyntheticEvent } from 'react';
import { t } from '../../messages';
import type { State } from '../../state/machine';
import { recordClip, type ClipRecording } from '../../transport/micClip';
import type { SecretKind } from '../../transport/types';
import { Icon } from '../../ui/Icon';
import { ProgressButton } from '../../ui/motion/ProgressButton';

const LABEL = { id: 'f_id', dob: 'f_dob', code: 'f_code' } as const;
const ORDER = ['sending'] as const;
const HELP = { id: 'f_id_h', dob: 'f_dob_h', code: 'f_code_h' } as const;

/**
 * An uncontrolled private field. The value lives only in the input until submit, then it goes to the
 * callback and the input is cleared. It is never in state, the DOM text, a log or a URL.
 * With onVoice the caller can speak the answer instead: the clip goes to the callback once and is not kept.
 */
export function SecretField({ kind, note, onSubmit, onVoice }: { kind: SecretKind; note: State['secretNote']; onSubmit: (value: string) => Promise<boolean>; onVoice?: (clip: ArrayBuffer) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [tooShort, setTooShort] = useState(false);
  const clip = useRef<ClipRecording | null>(null);
  const [listening, setListening] = useState(false);
  const [micFailed, setMicFailed] = useState(false);
  // Checking lasts until the answer changes the page: a new note, or the next ask. Nothing is guessed.
  const [sent, setSent] = useState<{ note: State['secretNote']; kind: SecretKind } | null>(null);
  const checking = sent !== null && sent.note === note && sent.kind === kind;

  useEffect(() => {
    const el = input.current;
    el?.focus();
    return () => {
      if (el) el.value = '';
      void clip.current?.stop().catch(() => undefined); // a recording never outlives its ask: it is dropped, not sent
      clip.current = null;
    };
  }, [kind]);

  const submit = (e: SyntheticEvent) => {
    e.preventDefault();
    const el = input.current;
    const value = el?.value.trim() ?? '';
    if (!el || value === '') return;
    if (kind === 'code' && !/^\d{6}$/.test(value)) {
      setTooShort(true);
      return;
    }
    setTooShort(false);
    el.value = '';
    setSent({ note, kind });
    void onSubmit(value).then((ok) => { if (!ok) setSent(null); });
  };

  const finish = async () => {
    const rec = clip.current;
    clip.current = null;
    setListening(false);
    if (!rec) return;
    try {
      onVoice?.(await rec.stop());
    } catch {
      setMicFailed(true);
    }
  };
  const voice = async () => {
    if (clip.current) return finish();
    setMicFailed(false);
    try {
      clip.current = await recordClip(() => { void finish(); });
      setListening(true);
    } catch {
      setMicFailed(true);
    }
  };

  const message = micFailed ? t('f_voice_denied') : tooShort ? t('code_len') : note ? (note.reason === 'dead' ? t('code_dead') : t('code_wrong', note.attemptsLeft ?? 0)) : '';
  return (
    <form className="comp" onSubmit={submit}>
      <label htmlFor="secret"><Icon name="lock" small />{t(LABEL[kind])}</label>
      <div className="f">
        <input
          ref={input} id="secret" className="in secure" type="password" autoComplete="off" aria-describedby="secret-h secret-m"
          {...(kind === 'code' ? { inputMode: 'numeric' as const, maxLength: 6 } : {})}
          onChange={() => { setTooShort(false); }}
        />
        <ProgressButton phase={checking ? 'sending' : 'idle'} order={ORDER} icon="send" label={t('f_send')} stages={{ sending: t('f_checking') }} />
        {onVoice ? (
          <button type="button" className="btn" aria-pressed={listening} onClick={() => { void voice(); }}>
            <Icon name="mic" />{listening ? t('f_voice_stop') : t('f_voice')}
          </button>
        ) : null}
      </div>
      <span className="hint" id="secret-h">{t(HELP[kind])}{onVoice ? ` ${t('f_voice_h')}` : ''}</span>
      {listening ? <span className="hint" role="status">{t('f_voice_on')}</span> : null}
      <span className="hint" id="secret-m" role="alert">{message}</span>
    </form>
  );
}
