import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import { t } from '../messages';
import { Icon } from './Icon';
import { Alert } from './parts';

export interface PinEntry {
  readonly pin: string;
  readonly customerId: string;
  readonly cardLast4: string;
}

const PIN_KEYS = ['1', '2', '3', '4', '5', '6', '7', '8', '9', 'clr', '0', 'send'];

/** The secure PIN pad. Digits go to a ref and to the callback only. The state holds a count, so no digit is ever in state or the DOM.
 * There is no phone-menu pad: nothing on the server reads menu keys (ADR 0095). */
export function Keypad({ onPin, wrong = false }: { onPin: (entry: PinEntry) => void; wrong?: boolean }) {
  const digits = useRef('');
  const idRef = useRef<HTMLInputElement>(null);
  const last4Ref = useRef<HTMLInputElement>(null);
  const wrongId = useId();
  const [count, setCount] = useState(0);

  const clear = () => {
    digits.current = '';
    if (idRef.current) idRef.current.value = '';
    if (last4Ref.current) last4Ref.current.value = '';
    setCount(0);
  };
  useEffect(() => () => {
    digits.current = '';
  }, []);

  useEffect(() => {
    if (wrong) idRef.current?.focus(); // a wrong PIN: back to the first field, under the message in this pad
  }, [wrong]);

  const press = (key: string) => {
    if (key === 'clr') {
      clear();
      return;
    }
    if (key === 'send') {
      const customerId = idRef.current?.value.trim() ?? '';
      const cardLast4 = last4Ref.current?.value.trim() ?? '';
      if (digits.current.length < 4 || customerId === '' || !/^\d{4}$/.test(cardLast4)) return;
      const entry = { pin: digits.current, customerId, cardLast4 };
      clear();
      onPin(entry);
      return;
    }
    if (digits.current.length < 8) {
      digits.current += key;
      setCount(digits.current.length);
    }
  };

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (/^[0-9]$/.test(e.key)) press(e.key);
  };

  const label = count ? t('kp_digits', count) : t('kp_none');
  return (
    <div className="kp secure" role="group" aria-label={t('kp_pin_h')} aria-describedby={wrong ? wrongId : undefined}>
      <div className="row"><b><Icon name="lock" /> {t('kp_pin_h')}</b></div>
      {wrong ? <div id={wrongId}><Alert tone="danger" icon="lock" role="alert" title={t('e_wrong_pin_h')}>{t('e_wrong_pin')}</Alert></div> : null}
      <p className="hint">{t('kp_pin_p')}</p>
      <div className="fields">
        <label>{t('kp_id')}<input ref={idRef} className="in secure" type="password" autoComplete="off" /></label>
        <label>{t('kp_last4')}<input ref={last4Ref} className="in secure" type="password" autoComplete="off" inputMode="numeric" maxLength={4} /></label>
      </div>
      <output className="kpd" aria-label={label}>{'• '.repeat(count).trim()}</output>
      <div className="keys" onKeyDown={onKeyDown}>
        {PIN_KEYS.map((k) =>
          k === 'clr' ? (
            <button key={k} type="button" className="fs-sm" onClick={() => { press(k); }}>{t('kp_clear')}</button>
          ) : k === 'send' ? (
            <button key={k} type="button" className="fs-sm" aria-disabled={count < 4 || undefined} onClick={() => { press(k); }}>{t('kp_send')}</button>
          ) : (
            <button key={k} type="button" onClick={() => { press(k); }}>{k}</button>
          ),
        )}
      </div>
    </div>
  );
}
