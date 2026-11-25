import { Button, Panel, Pill, UntrustedText, formatDuration } from '@/ui';
import type { Offer } from '@/api';
import { messages as m } from './messages';
import { deskTestIds } from './testIds';

interface OfferCardProps {
  readonly offer: Offer;
  /** Epoch ms. */
  readonly now: number;
  readonly busy: boolean;
  readonly onAccept: (offer: Offer) => void;
  readonly onDecline: (offer: Offer) => void;
}

/** One offer: what it is, how long is left, and the two choices. The summary is masked by the server and shown as untrusted text. */
export function OfferCard({ offer, now, busy, onAccept, onDecline }: OfferCardProps) {
  const left = Math.max(0, Math.ceil(offer.offerExpires - now / 1000));
  const expired = left === 0;
  const kind = offer.kind === 'voice' ? m.offer.voice : m.offer.chat;
  return (
    <div data-testid={deskTestIds.offer} role="group" aria-label={m.offer.labelFor(kind)}>
      <Panel title={kind}>
        <div className="col g3 desk-offer">
          <div className="row g2">
            <Pill tone={offer.priority === 'high' ? 'warning' : 'unverified'}>{offer.priority === 'high' ? m.offer.high : m.offer.normal}</Pill>
            {offer.verification && <Pill tone={offer.verification.startsWith('verified') ? 'verified' : 'unverified'}>{offer.verification}</Pill>}
            {!expired && <span className="sm">{m.offer.expiresIn(formatDuration(left))}</span>}
          </div>
          {offer.transferredFrom && <p className="sm"><UntrustedText text={m.offer.transferredFrom(offer.transferredFrom)} /></p>}
          <dl className="kv">
            <dt>{m.offer.reason}</dt>
            <dd><UntrustedText text={offer.reason} /></dd>
            <dt>{m.offer.trigger}</dt>
            <dd>{offer.trigger === 'transfer' ? <>{m.offer.triggerTransfer} <span className="mono xs muted">{offer.trigger}</span></> : <UntrustedText text={offer.trigger} />}</dd>
            <dt>{m.offer.summary}</dt>
            <dd><UntrustedText text={offer.summary} /></dd>
          </dl>
          <div className="row g2">
            <Button variant="primary" icon="phone" {...(expired ? { disabledReason: m.offer.expired } : {})} loading={busy} onClick={() => { onAccept(offer); }}>{m.offer.accept}</Button>
            <Button onClick={() => { onDecline(offer); }}>{m.offer.decline}</Button>
          </div>
        </div>
      </Panel>
    </div>
  );
}
