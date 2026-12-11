import { useEffect } from 'react';
import type { Offer } from '@/api';
import { unlockSound, useNewIdBeep } from '@/ui';
import { messages as m } from './messages';

const FLASH_MS = 1000;

/** Asked when the person goes Ready, never at page load. */
export function askForAttention(): void {
  void unlockSound();
  if (typeof Notification !== 'undefined' && Notification.permission === 'default') void Notification.requestPermission().catch(() => undefined);
}

/** For offers that arrive while the desk waits: a beep (if `sound`), a flashing tab title and a notification. Pass
 *  undefined when the desk is not waiting for offers. The notification text carries no personal value. */
export function useOfferAlert(offers: readonly Offer[] | undefined, sound: boolean): { blocked: boolean; enable: () => void } {
  const waiting = offers !== undefined && offers.length > 0;
  const beeper = useNewIdBeep(offers?.map((o) => o.eid), sound, {
    first: true,
    onNew: () => { if (typeof Notification !== 'undefined' && Notification.permission === 'granted') new Notification(m.alert.notification, { tag: 'synapse-offer' }); },
  });

  useEffect(() => {
    if (!waiting) return;
    const original = document.title;
    let on = true;
    document.title = m.alert.title;
    const timer = setInterval(() => { on = !on; document.title = on ? m.alert.title : original; }, FLASH_MS);
    return () => { clearInterval(timer); document.title = original; };
  }, [waiting]);

  return beeper;
}
