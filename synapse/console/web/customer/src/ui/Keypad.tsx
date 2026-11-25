import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import { t } from '../messages';
import { Icon } from './Icon';
import { Alert } from './parts';

export interface PinEntry {
  readonly pin: string;
  readonly customerId: string;
  readonly cardLast4: string;
}

const DTMF_KEYS = ['1', '2', '3', '4', '5', '6', '7', '8', '9', '*', '0', '#'];
const PIN_KEYS = ['1', '2', '3', '4', '5', '6', '7', '8', '9', 'clr', '0', 'send'];

/** Digits go to a ref and to the callback only. The state holds a count, so no digit is ever in state or the DOM. */
export function Keypad({ mode, onDtmf, onPin, wrong = false }: { mode: 'dtmf' | 'pin'; onDtmf?: (key: string) => void; onPin?: (entry: PinEntry) => void; wrong?: boolean }) {
  const pin = mode === 'pin';
  const digits = useRef('');
  const idRef = useRef<HTMLInputElement>(null);
  const last4Ref = useRef<HTMLInputElement>(null);
  const wrongId = useId();
  const [count, setCount] = useState(0);
  const [pressed, setPressed] = useState('');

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
    if (!pin) {
      setPressed((p) => (p + key).slice(-12));
      onDtmf?.(key);
      return;
    }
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
      onPin?.(entry);
      return;
    }
    if (digits.current.length < 8) {
      digits.current += key;
      setCount(digits.current.length);
    }
  };

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (/^[0-9]$/.test(e.key) || (!pin && /^[*#]$/.test(e.key))) press(e.key);
  };

  const label = pin ? (count ? t('kp_digits', count) : t('kp_none')) : `${t('kp_dtmf_out')} ${pressed || t('kp_none')}`;
  return (
    <div className={`kp ${pin ? 'secure' : ''}`.trim()} role="group" aria-label={pin ? t('kp_pin_h') : t('kp_h')} aria-describedby={pin && wrong ? wrongId : undefined}>
      {pin ? (
        <>
          <div className="row"><b><Icon name="lock" /> {t('kp_pin_h')}</b></div>
          {wrong ? <div id={wrongId}><Alert tone="danger" icon="lock" role="alert" title={t('e_wrong_pin_h')}>{t('e_wrong_pin')}</Alert></div> : null}
          <p className="hint">{t('kp_pin_p')}</p>
          <div className="fields">
            <label>{t('kp_id')}<input ref={idRef} className="in secure" type="password" autoComplete="off" /></label>
            <label>{t('kp_last4')}<input ref={last4Ref} className="in secure" type="password" autoComplete="off" inputMode="numeric" maxLength={4} /></label>
          </div>
        </>
      ) : (
        <p className="hint">{t('kp_dtmf')}</p>
      )}
      <output className="kpd" aria-label={label}>{pin ? '• '.repeat(count).trim() : pressed}</output>
      <div className="keys" onKeyDown={onKeyDown}>
        {(pin ? PIN_KEYS : DTMF_KEYS).map((k) =>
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
