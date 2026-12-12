import { Icon, UntrustedText } from '@/ui';
import { messages } from './messages';

interface CallerCardProps {
  /** Both missing means the demo could not say who this is. */
  readonly name?: string | undefined;
  readonly last4?: string | undefined;
}

/** "Pretend to be": who the tester is acting as. */
export function CallerCard({ name, last4 }: CallerCardProps) {
  const m = messages.card;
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
    </section>
  );
}
