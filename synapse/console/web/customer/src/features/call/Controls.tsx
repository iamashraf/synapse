import { useState } from 'react';
import { t } from '../../messages';
import type { Actions } from '../../state/useCaller';
import type { State } from '../../state/machine';
import { Keypad } from '../../ui/Keypad';
import { Btn } from '../../ui/parts';

/** Mute, keypad, continue in chat, end call, and the keypad itself. The PIN keypad opens whenever the assistant expects a PIN. */
export function Controls({ state, actions, keypad = true }: { state: State; actions: Actions; keypad?: boolean }) {
  const [kp, setKp] = useState(false);
  const [pinOpen, setPinOpen] = useState(false); // the agent's synapse.expect attribute opens it on a voice call; the caller can also open it
  const [padCall, setPadCall] = useState(state.call);
  if (padCall !== state.call) { setPadCall(state.call); setPinOpen(false); } // a pad opened in one call state does not outlive it
  const pin = state.expect === 'pin' || pinOpen;
  return (
    <>
      <div className="ctl">
        <Btn icon={state.muted ? 'mic-off' : 'mic'} aria-pressed={state.muted} onClick={() => { void actions.mute(!state.muted); }}>
          {state.muted ? t('btn_unmute') : t('btn_mute')}
        </Btn>
        <Btn icon="keypad" aria-pressed={kp || pin} onClick={() => { setKp(!kp); }}>{t('btn_kp')}</Btn>
        {keypad ? <Btn icon="lock" aria-pressed={pin} onClick={() => { setPinOpen(!pinOpen); }}>{t('btn_pin')}</Btn> : null}
        <Btn icon="chat" onClick={() => { void actions.switchTo('chat'); }}>{t('btn_tochat')}</Btn>
        <Btn variant="end" icon="phone-off" onClick={() => { void actions.hangup(); }}>{t('btn_end')}</Btn>
      </div>
      {keypad && pin ? <Keypad mode="pin" onPin={(entry) => { setPinOpen(false); void actions.keypad(entry); }} /> : null}
      {keypad && !pin && kp ? <Keypad mode="dtmf" onDtmf={(key) => { void actions.keypad({ dtmf: key }); }} /> : null}
    </>
  );
}
