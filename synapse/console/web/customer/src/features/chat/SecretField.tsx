import { useEffect, useRef, useState, type SyntheticEvent } from 'react';
import { t } from '../../messages';
import type { State } from '../../state/machine';
import type { SecretKind } from '../../transport/types';
import { Icon } from '../../ui/Icon';

const LABEL = { id: 'f_id', dob: 'f_dob', code: 'f_code' } as const;
const HELP = { id: 'f_id_h', dob: 'f_dob_h', code: 'f_code_h' } as const;

/**
 * An uncontrolled private field. The value lives only in the input until submit, then it goes to the
 * callback and the input is cleared. It is never in state, the DOM text, a log or a URL.
 */
export function SecretField({ kind, note, onSubmit }: { kind: SecretKind; note: State['secretNote']; onSubmit: (value: string) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [tooShort, setTooShort] = useState(false);

  useEffect(() => {
    const el = input.current;
    el?.focus();
    return () => {
      if (el) el.value = '';
    };
  }, [kind]);

  const submit = (e: SyntheticEvent) => {
    e.preventDefault();
    const el = input.current;
    const value = el?.value.trim() ?? '';
    if (!el || value === '') return;
    if (kind === 'code' && !/^\d{6}$/.test(value)) {
      setTooShort(true); // a wrong length is not a wrong code: no attempt is spent and the copy says so
      return;
    }
    setTooShort(false);
    el.value = '';
    onSubmit(value);
  };

  const message = tooShort ? t('code_len') : note ? (note.reason === 'dead' ? t('code_dead') : t('code_wrong', note.attemptsLeft ?? 0)) : '';
  return (
    <form className="comp" onSubmit={submit}>
      <label htmlFor="secret"><Icon name="lock" small />{t(LABEL[kind])}</label>
      <div className="f">
        <input
          ref={input} id="secret" className="in secure" type="password" autoComplete="off" aria-describedby="secret-h secret-m"
          {...(kind === 'code' ? { inputMode: 'numeric' as const, maxLength: 6 } : {})}
          onChange={() => { setTooShort(false); }}
        />
        <button type="submit" className="btn primary"><Icon name="send" />{t('f_send')}</button>
      </div>
      <span className="hint" id="secret-h">{t(HELP[kind])}</span>
      <span className="hint" id="secret-m" role="alert">{message}</span>
    </form>
  );
}
