import { useEffect, useState } from 'react';
import { Banner, Button, Panel } from '@/ui';
import '../StatesScreen.css';

const REVEAL_MS = 10_000;
/** A made-up card number. Fixtures hold no real data. */
const FULL = '4000 0000 0000 1111';
const MASKED = '•••• •••• •••• 1111';

/** Masked values show the last 4. Reveal is a click, is audited, shows for 10 s and says so (design 10.7). */
export function MaskedValuePanel() {
  const [revealed, setRevealed] = useState(false);

  useEffect(() => {
    if (!revealed) return;
    const timer = setTimeout(() => {
      setRevealed(false);
    }, REVEAL_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [revealed]);

  return (
    <Panel title="Masked value, audited reveal">
      <div className="col g3">
        <dl className="states-kv">
          <dt>Card number</dt>
          <dd>
            <span className="states-mask">{revealed ? FULL : MASKED}</span>
          </dd>
        </dl>
        {revealed ? (
          <Banner tone="warning" title="Shown to you only.">
            Written to the audit log with your name and the call id. Hides again in 10 s.
          </Banner>
        ) : (
          <div className="row">
            <Button
              size="sm"
              icon="eye"
              onClick={() => {
                setRevealed(true);
              }}
            >
              Reveal
            </Button>
            <span className="xs muted">Audited</span>
          </div>
        )}
      </div>
    </Panel>
  );
}
