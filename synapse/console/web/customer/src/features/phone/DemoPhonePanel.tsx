import { useEffect, useState } from 'react';
import type { DemoPhone } from '../../transport/types';
import { Icon } from '../../ui/Icon';

/** Demo only, read-only. Polls the phone while mounted and drops the code on unmount. Loaded by dynamic import under VITE_DEMO_PHONE. */
export default function DemoPhonePanel({ phone }: { phone: DemoPhone }) {
  const [shown, setShown] = useState<{ code: string; last2: string } | undefined>();
  useEffect(() => {
    let live = true;
    const poll = () => {
      void phone.read().then((r) => { if (live) setShown(r ? { code: r.code, last2: r.contactLast2 } : undefined); });
    };
    poll();
    const id = setInterval(poll, 2000);
    return () => {
      live = false;
      clearInterval(id);
      setShown(undefined);
    };
  }, [phone]);
  return (
    <div className="phone" role="group" aria-label="Demo phone (not shown in production)">
      <span className="h"><Icon name="phone" small />Demo phone{shown ? `, number ending ${shown.last2}` : ''}</span>
      {shown ? (
        <>
          <span className="sr">Text message on your phone</span>
          Synapse Bank: your code is
          <span className="code">{shown.code}</span>
          <span className="hint">Do not share this code with anyone.</span>
        </>
      ) : (
        <span className="hint">No code has been sent yet.</span>
      )}
    </div>
  );
}
