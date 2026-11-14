import { useState } from 'react';
import { Button, Icon, UntrustedText, useToast } from '@/ui';
import { messages } from './messages';

interface CallerCardProps {
  /** Both missing means the demo could not say who this is. */
  readonly name?: string | undefined;
  readonly last4?: string | undefined;
  /** The one-time code, when there is one. Nothing supplies it yet. */
  readonly code?: string;
}

/** "Pretend to be": who the tester is acting as, and a slot for the one-time code. */
export function CallerCard({ name, last4, code }: CallerCardProps) {
  const m = messages.card;
  const toast = useToast();
  const [copied, setCopied] = useState(false);
  const copy = () => {
    if (code === undefined) return;
    const failed = () => { toast.push({ tone: 'danger', title: m.copyFailed }); };
    if (typeof navigator.clipboard === 'undefined') failed();
    else navigator.clipboard.writeText(code).then(() => { setCopied(true); toast.push({ tone: 'success', title: m.copied }); }, failed);
  };
  const known = name !== undefined && last4 !== undefined;
  return (
    <section className="tc" aria-labelledby="tc-heading">
      <h3 id="tc-heading" className="tc-title">{m.heading}</h3>
      {known ? (
        <>
          <div className="tchead">
            <span className="tcico"><Icon name="user" /></span>
            <div className="tcname"><span className="tcn"><UntrustedText text={name} /></span><span className="pill"><Icon name="info" size="sm" />{m.testCustomer}</span></div>
          </div>
          <div className="tcrow"><span className="lbl"><Icon name="card" /> {m.cardEnding}</span><span className="last4">{last4}</span></div>
          <p className="sm tc-hint">{m.pinHint}</p>
        </>
      ) : (
        <p className="sm tc-na"><Icon name="info" /> <span>{m.unavailable}</span></p>
      )}
      <div className="tc-otprow">
        <div className={code === undefined ? 'otp waiting' : 'otp'} role="status" aria-live="polite">
          {code === undefined ? m.otpWaiting : (
            <>
              <span className="lbl">{m.otpLabel}</span>
              <span className="code" aria-hidden="true">{code}</span>
              <span className="sr">{m.otpSpoken(code)}</span>
              {copied && <span className="sr">{m.copied}</span>}
            </>
          )}
        </div>
        {code !== undefined && <Button size="sm" icon="copy" aria-label={m.copyLabel} onClick={copy}>{m.copy}</Button>}
      </div>
    </section>
  );
}
