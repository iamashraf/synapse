import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { t } from '../../messages';
import { Icon } from '../../ui/Icon';
import { Alert, Btn } from '../../ui/parts';

const FOCUSABLE = 'button:not([disabled]), a[href], input, select, textarea, [tabindex]:not([tabindex="-1"])';

/** The confirmation dialog: focus starts on Cancel, Tab stays inside, Escape closes. */
function Confirm({ onCancel, onConfirm, failed, busy }: { onCancel: () => void; onConfirm: () => void; failed: boolean; busy: boolean }) {
  const box = useRef<HTMLDivElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  useEffect(() => { cancel.current?.focus(); }, []);
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      onCancel();
    } else if (e.key === 'Tab') {
      const nodes = [...(box.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? [])];
      if (nodes.length === 0) return;
      e.preventDefault();
      const at = nodes.findIndex((n) => n === document.activeElement);
      nodes[(at + (e.shiftKey ? -1 : 1) + nodes.length) % nodes.length]?.focus();
    }
  };
  return (
    <div className="scrim">
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="dlg-h" ref={box} onKeyDown={onKeyDown}>
        <div className="dh" id="dlg-h">{t('dlg_h')}</div>
        <div className="db">
          <p>{t('dlg_p')}</p>
          <p>{t('dlg_p2')}</p>
          {failed ? <p role="alert" className="hint">{t('priv_failed')}</p> : null}
        </div>
        <div className="df">
          <button type="button" className="btn" ref={cancel} onClick={onCancel}>{t('dlg_no')}</button>
          <Btn variant="dangerbtn" icon="trash" disabled={busy} onClick={onConfirm}>{t('dlg_yes')}</Btn>
        </div>
      </div>
    </div>
  );
}

export function ForgetVoice({ allowed, done, off, onForget }: { allowed: boolean; done: boolean; off: boolean; onForget: () => Promise<boolean> }) {
  const [open, setOpen] = useState(false);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const close = () => {
    setOpen(false);
    setFailed(false);
    opener.current?.focus(); // focus returns to the button that opened the dialog
  };
  const confirm = async () => {
    setBusy(true);
    const ok = await onForget();
    setBusy(false);
    if (ok) close(); // done is shown only after the server said yes
    else setFailed(true);
  };
  return (
    <section className="priv" id="priv" aria-labelledby="h-priv">
      <div className="tx">
        <h2 id="h-priv"><Icon name="lock" /> {t('priv_h')}</h2>
        {done || off ? null : <p className="hint">{t('priv_p')}</p>}
      </div>
      {done ? (
        <Alert tone="verified" icon="check" role="status">{t('priv_done')}</Alert>
      ) : off ? (
        <p className="hint" role="status">{t('priv_off')}</p>
      ) : (
        <div>
          <button
            ref={opener} type="button" className="btn" aria-haspopup="dialog" aria-disabled={!allowed || undefined}
            {...(allowed ? {} : { 'aria-describedby': 'priv-why' })}
            onClick={() => { if (allowed) setOpen(true); }}
          >
            <Icon name="trash" />{t('priv_btn')}&hellip;
          </button>
          {allowed ? null : <p className="hint mt-1" id="priv-why">{t('priv_why')}</p>}
        </div>
      )}
      {open ? <Confirm onCancel={close} onConfirm={() => { void confirm(); }} failed={failed} busy={busy} /> : null}
    </section>
  );
}
