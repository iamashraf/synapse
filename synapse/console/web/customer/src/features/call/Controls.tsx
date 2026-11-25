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
  const [dismissed, setDismissed] = useState(false); // the caller closed the agent's pad: it stays closed until the agent asks again
  if (dismissed && state.expect !== 'pin') setDismissed(false);
  const wrong = state.error === 'wrong_pin';
  const [sawWrong, setSawWrong] = useState(false);
  if (wrong !== sawWrong) { setSawWrong(wrong); if (wrong) { setPinOpen(true); setDismissed(false); } } // a wrong PIN reopens the pad
  const pin = (state.expect === 'pin' && !dismissed) || pinOpen;
  return (
    <>
      <div className="ctl">
        <Btn icon={state.muted ? 'mic-off' : 'mic'} aria-pressed={state.muted} onClick={() => { void actions.mute(!state.muted); }}>
          {state.muted ? t('btn_unmute') : t('btn_mute')}
        </Btn>
        <Btn icon="keypad" aria-pressed={kp || pin} onClick={() => { setKp(!kp); }}>{t('btn_kp')}</Btn>
        {keypad ? <Btn icon="lock" aria-pressed={pin} onClick={() => { if (pin) { setPinOpen(false); setDismissed(true); } else setPinOpen(true); }}>{t('btn_pin')}</Btn> : null}
        <Btn icon="chat" onClick={() => { void actions.switchTo('chat'); }}>{t('btn_tochat')}</Btn>
        <Btn variant="end" icon="phone-off" onClick={() => { void actions.hangup(); }}>{t('btn_end')}</Btn>
      </div>
      {keypad && pin ? <Keypad mode="pin" wrong={wrong} onPin={(entry) => { setPinOpen(false); actions.dismissError(); void actions.keypad(entry); }} /> : null}
      {keypad && !pin && kp ? <Keypad mode="dtmf" onDtmf={(key) => { void actions.keypad({ dtmf: key }); }} /> : null}
    </>
  );
}
