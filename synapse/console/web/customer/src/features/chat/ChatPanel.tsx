import { useEffect, useState, type ReactNode } from 'react';
import { DL_WINDOW_MIN, t, type MsgKey } from '../../messages';
import { isActive, type State } from '../../state/machine';
import type { Actions } from '../../state/useCaller';
import { saveBlob } from '../../ui/download';
import { ErrorAlert } from '../../ui/ErrorAlert';
import { Icon } from '../../ui/Icon';
import { Keypad } from '../../ui/Keypad';
import { Alert, Btn, Pill } from '../../ui/parts';
import { HoldConfirm } from '../../ui/motion/HoldConfirm';
import { Composer } from './Composer';
import { Log } from './Log';
import { SecretField } from './SecretField';
import type { ErrorCode } from '../../transport/types';
import { Steps } from './Steps';

/** A refusal or a limit says what happened; anything else is a connection problem. */
const CHAT_TITLES: Partial<Record<ErrorCode, MsgKey>> = { refused: 'e_refused_h', rate: 'e_rate_h', too_long: 'e_too_long_h' };

export function ChatPanel({ state, actions, down, phoneSlot }: { state: State; actions: Actions; down: boolean; phoneSlot?: ReactNode }) {
  const [endq, setEndq] = useState(false);
  const [dlFailed, setDlFailed] = useState(false);
  const position = state.queue?.position;
  const human = state.agent !== null && state.mode === 'chat';
  const queued = state.queue !== null && state.mode === 'chat';
  const ended = state.chatEnded;
  const [lapsed, setLapsed] = useState(false);
  useEffect(() => {
    if (!ended) return undefined;
    const id = setTimeout(() => { setLapsed(true); }, DL_WINDOW_MIN * 60_000);
    return () => { clearTimeout(id); setLapsed(false); };
  }, [ended]);
  const onCall = isActive(state) && state.mode === 'call';
  const who = human ? <Pill tone="human" icon="headset">{t('who_person')}</Pill> : queued ? <Pill tone="warning" icon="clock">{t('hold_status')}</Pill> : <Pill tone="ai" icon="bot">{t('who_ai')}</Pill>;
  const download = async () => {
    const blob = await actions.download();
    setDlFailed(!blob);
    if (blob) saveBlob(blob);
  };

  const kind = state.expect;
  let bottom: ReactNode;
  if (down) bottom = <div className="comp"><p className="hint">{t('down_short')}</p></div>;
  else if (ended) {
    bottom = (
      <div className="comp">
        <p><b>{t('ended_h')}</b></p>
        <p className="hint">{t('ended_p')}</p>
        {dlFailed ? <p className="hint" role="status">{t('dl_failed')}</p> : null}
        <div className="row">
          {lapsed ? null : <Btn icon="download" onClick={() => { void download(); }}>{t('menu_dl')}</Btn>}
          <Btn variant="primary" icon="chat" onClick={actions.newSession}>{t('ended_new')}</Btn>
        </div>
      </div>
    );
  } else if (onCall) {
    bottom = (
      <div className="comp">
        <p className="hint">{t('chat_on_call')}</p>
        <div className="row"><Btn variant="primary" icon="chat" onClick={() => { void actions.switchTo('chat'); }}>{t('btn_tochat')}</Btn></div>
      </div>
    );
  } else if (kind === 'pin') bottom = <div className="comp"><Keypad wrong={state.error === 'wrong_pin'} onPin={(entry) => { actions.dismissError(); void actions.keypad(entry); }} /></div>;
  else if (kind === 'id' || kind === 'dob' || kind === 'code') {
    bottom = (
      <>
        {kind === 'code' ? phoneSlot : null}
        <SecretField kind={kind} note={state.secretNote} onSubmit={(value) => { void actions.submitSecret(kind, value); }} onVoice={(clip) => { void actions.speakSecret(kind, clip); }} />
      </>
    );
  } else bottom = <Composer chips={state.items.length === 0} replies={state.items.filter((i) => i.from === 'assistant' || i.from === 'agent').length} onSend={actions.sendMessage} />;

  return (
    <section className={`panel ${human ? 'human' : queued || ended ? '' : 'ai'} ${down ? 'off' : ''}`.replace(/\s+/g, ' ').trim()} id="chat" aria-labelledby="h-chat">
      <header>
        <h2 id="h-chat"><Icon name="chat" />{t('chat_h')}</h2>
        {down ? null : who}
        <div className={isActive(state) ? 'row hd-row' : 'row'}>
          <Btn small icon="phone" disabled={down || ended || onCall || state.call !== 'idle'} onClick={() => { void actions.startCall(); }}>{t('btn_tocall')}</Btn>
          {isActive(state) ? (
            <>
              <Btn small icon="download" onClick={() => { void download(); }}>{t('menu_dl')}</Btn>
              <Btn small icon="x" disabled={down || ended} onClick={() => { setEndq(true); }}>{t('menu_end')}</Btn>
            </>
          ) : null}
        </div>
      </header>
      <Steps expect={state.expect} />
      {state.error && state.error !== 'wrong_pin' && state.tab === 'chat' ? <div className="alert-slot"><ErrorAlert code={state.error} title={t(CHAT_TITLES[state.error] ?? 'err_h')} onDismiss={actions.dismissError} /></div> : null}
      {queued ? (
        <Alert className="top" icon="clock" role="status" title={t('q_h')} actions={<Btn onClick={actions.dismissQueue}>{t('q_cancel')}</Btn>}>
          {position === undefined ? t('q_wait') : t('q_pos', position)}
        </Alert>
      ) : null}
      {state.warn ? (
        <Alert className="top" tone="warning" icon="clock" role="alert" title={t('warn_h')} actions={<Btn variant="primary" onClick={actions.dismissWarn}>{t('warn_btn')}</Btn>}>{t('warn_p')}</Alert>
      ) : null}
      {endq ? (
        <Alert className="top" tone="warning" icon="alert" role="alert" title={t('endq_h')} actions={<><HoldConfirm hint={t('hold_end_h')} onConfirm={() => { setEndq(false); void actions.hangup(); }}>{t('hold_end')}</HoldConfirm><Btn variant="end" onClick={() => { setEndq(false); void actions.hangup(); }}>{t('endq_yes')}</Btn><Btn onClick={() => { setEndq(false); }}>{t('endq_no')}</Btn></>}>{t('endq_p')}</Alert>
      ) : null}
      <Log state={state} />
      {bottom}
    </section>
  );
}
