import { useEffect, useRef, useState, type ReactNode } from 'react';
import { t } from '../../messages';
import type { State } from '../../state/machine';
import type { Actions } from '../../state/useCaller';
import type { LineInfo } from '../../transport/types';
import { Icon } from '../../ui/Icon';
import { ErrorAlert } from '../../ui/ErrorAlert';
import { Alert, Btn, Pill } from '../../ui/parts';
import { Controls } from './Controls';
import { Feedback } from './Feedback';
import { LineChooser } from './LineChooser';
import { clock } from './format';

/** Same shape as the gateway's DIALED (synapse/customer/app.py): E.164-shaped. */
const DIALED = /^\+[1-9][0-9]{6,14}$/;

function DialField({ value, bad, onChange }: { value: string; bad: boolean; onChange: (v: string) => void }) {
  return (
    <div className="dial">
      <label htmlFor="dial">{t('dial_label')}</label>
      <input id="dial" className="in" type="tel" inputMode="tel" autoComplete="off" placeholder="+15550100123" value={value}
        aria-invalid={bad} aria-describedby="dial-h" onChange={(e) => { onChange(e.target.value); }} />
      <small id="dial-h">{t('dial_help')}</small>
    </div>
  );
}

const Status = ({ children, spin = false }: { children: ReactNode; spin?: boolean }) => (
  <p className="status">{spin ? <span className="spin" /> : null}{children}</p>
);

function Display({ label, seconds, paused = false }: { label: string; seconds?: number; paused?: boolean }) {
  const time = clock(seconds ?? 0);
  return (
    <div className="numdisp">
      <span className="n">{label}</span>
      <span className="t" role="timer" aria-label={t(paused ? 'timer_paused' : 'timer', time)}>{time}</span>
    </div>
  );
}

/** Device names as the browser reports them (labels exist only once the microphone is allowed). Unknown stays unknown. */
function useDeviceNames(on: boolean): { mic?: string; spk?: string } {
  const [names, setNames] = useState<{ mic?: string; spk?: string }>({});
  useEffect(() => {
    if (!on) return;
    let live = true;
    void (navigator as { mediaDevices?: MediaDevices }).mediaDevices?.enumerateDevices().then((all) => {
      const pick = (kind: string) => (all.find((d) => d.kind === kind && d.deviceId === 'default' && d.label) ?? all.find((d) => d.kind === kind && d.label))?.label;
      const mic = pick('audioinput');
      const spk = pick('audiooutput');
      if (live) setNames({ ...(mic ? { mic } : {}), ...(spk ? { spk } : {}) });
    }, () => undefined);
    return () => { live = false; };
  }, [on]);
  return names;
}

function Devices({ mic, level, connected = false }: { mic: ReactNode; level?: string; connected?: boolean }) {
  const names = useDeviceNames(connected);
  return (
    <dl className="dev">
      <dt>{t('dev_mic')}</dt><dd>{mic === null ? (names.mic ?? t('dev_unknown')) : mic}</dd>
      <dt>{t('dev_spk')}</dt><dd>{connected ? (names.spk ?? t('dev_unknown')) : t('dev_unknown')}</dd>
      {connected ? <><dt>{t('dev_conn')}</dt><dd>{t('conn_ok')}</dd></> : null}
      {level ? <><dt>{t('dev_level')}</dt><dd>{level}</dd></> : null}
    </dl>
  );
}

export function CallPanel({ state, actions, lines, down }: { state: State; actions: Actions; lines: readonly LineInfo[]; down: boolean }) {
  const { call } = state;
  const [dial, setDial] = useState(''); // component state only: never stored
  const [dialBad, setDialBad] = useState(false);
  const startDialled = () => {
    const n = dial.trim();
    if (n !== '' && !DIALED.test(n)) { setDialBad(true); return; }
    void actions.startCall(n === '' ? undefined : n);
  };
  const label = lines.find((l) => l.key === state.line)?.label ?? t('call_h');
  const body = useRef<HTMLDivElement>(null);
  const first = useRef(true);
  // After a state change, move focus to the new state if the user was in this panel (never steal it from the chat box).
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    const here = body.current;
    const active = document.activeElement;
    if (here && (active === document.body || here.contains(active) || active === null)) here.focus();
  }, [call]);

  const who = call === 'agent' ? 'human' : call === 'live' || call === 'connecting' ? 'ai' : '';
  const ctx = state.ctx ? <Alert tone="verified" icon="shield" role="status">{t('conn_ctx')}</Alert> : null;
  let content: ReactNode;
  if (down) {
    content = (
      <>
        <p>{t('down_short')}</p>
        <p className="numdisp"><span className="n"><a href="tel:08005550100">{t('down_num')}</a></span></p>
        <Btn disabled>{t('down_btn')}</Btn>
      </>
    );
  } else if (call === 'idle') {
    content = (
      <>
        <LineChooser lines={lines} value={state.line} onChange={actions.chooseLine} />
        <DialField value={dial} bad={dialBad} onChange={(v) => { setDial(v); setDialBad(false); }} />
        <p className="hint">{t('call_hint')}</p>
        <Btn variant="primary" icon="phone" onClick={startDialled}>{t('call_btn')}</Btn>
        <Devices mic={t('mic_unasked')} />
      </>
    );
  } else if (call === 'perm') {
    content = (
      <>
        <Status spin>{t('perm_status')}</Status>
        <Alert icon="mic" title={t('perm_h')} actions={<Btn onClick={() => { void actions.switchTo('chat'); }}>{t('perm_chat')}</Btn>}>{t('perm_p')}</Alert>
        <Devices mic={t('mic_wait')} />
      </>
    );
  } else if (call === 'denied') {
    content = (
      <>
        <Alert tone="danger" icon="mic-off" role="alert" title={t('deny_h')} actions={<><Btn variant="primary" onClick={() => { void actions.startCall(); }}>{t('retry')}</Btn><Btn icon="chat" onClick={() => { void actions.switchTo('chat'); }}>{t('perm_chat')}</Btn></>}>
          {t('deny_p')}
          <ol className="list-deny"><li>{t('deny_s1')}</li><li>{t('deny_s2')}</li><li>{t('deny_s3')}</li></ol>
        </Alert>
        <Devices mic={<Pill tone="danger" icon="x">{t('mic_blocked')}</Pill>} />
      </>
    );
  } else if (call === 'connecting') {
    content = (
      <>
        {ctx}
        <Status spin>{t('conn_status')}</Status>
        <Display label={label} />
        <Btn icon="x" onClick={() => { void actions.cancelCall(); }}>{t('conn_cancel')}</Btn>
      </>
    );
  } else if (call === 'live') {
    content = (
      <>
        {ctx}
        <Status><Pill tone="live" icon="phone">{t('live_status')}</Pill></Status>
        <Display label={label} seconds={state.seconds} />
        <Controls state={state} actions={actions} />
        <Devices connected mic={null} level={state.muted ? t('lvl_muted') : t('lvl_ok')} />
      </>
    );
  } else if (call === 'hold') {
    content = (
      <>
        <Status><Pill tone="warning" icon="clock">{t('hold_status')}</Pill></Status>
        <Display label={label} seconds={state.seconds} />
        <Alert icon="clock" role="status" title={state.queue?.position === undefined ? t('hold_wait') : t('hold_pos', state.queue.position)}>
          {state.queue?.etaMinutes === undefined ? null : <>{t('hold_eta', state.queue.etaMinutes)}<br /></>}
          {t('hold_note')}
        </Alert>
        <Controls state={state} actions={actions} keypad={false} />
      </>
    );
  } else if (call === 'agent') {
    const name = state.agent ?? '';
    content = (
      <>
        <Status><Pill tone="human" icon="headset">{t('agent_status', name)}</Pill></Status>
        <Display label={label} seconds={state.seconds} />
        <Alert tone="verified" icon="shield">{t('agent_note', name)}</Alert>
        <Controls state={state} actions={actions} />
        <Devices connected mic={null} level={state.muted ? t('lvl_muted') : t('lvl_ok')} />
      </>
    );
  } else if (call === 'recon') {
    content = (
      <>
        <Alert tone="warning" icon="wifi" role="alert" title={t('rec_h')} actions={<><Btn icon="chat" onClick={() => { void actions.switchTo('chat'); }}>{t('btn_tochat')}</Btn><Btn variant="end" icon="phone-off" onClick={() => { void actions.hangup(); }}>{t('btn_end')}</Btn></>}>{t('rec_p')}</Alert>
        <Display label={label} seconds={state.seconds} paused />
        <Status spin>{t('rec_s')}</Status>
      </>
    );
  } else {
    content = (
      <>
        <Status><Pill icon="phone-off">{t('end_h')}</Pill></Status>
        {state.endedBy === 'staff' && <p>{t('end_staff')}</p>}
        <p>{t('end_p', clock(state.seconds))} <span className="hint">{t('end_ctx')}</span></p>
        {state.feedback === 'sent' ? (
          <Alert tone="verified" icon="check" role="status" title={t('fb_thanks')} actions={<Btn variant="primary" icon="phone" onClick={actions.newSession}>{t('fb_again')}</Btn>} />
        ) : (
          <Feedback onSend={actions.sendFeedback} onSkip={actions.newSession} />
        )}
      </>
    );
  }
  const whoPill = who === 'human' ? <Pill tone="human" icon="headset">{t('who_person')}</Pill> : who === 'ai' ? <Pill tone="ai" icon="bot">{t('who_ai')}</Pill> : null;
  return (
    <section className={`panel ${who} ${down ? 'off' : ''}`.replace(/\s+/g, ' ').trim()} id="call" aria-labelledby="h-call">
      <header>
        <h2 id="h-call"><Icon name="phone" />{t('call_h')}</h2>
        {whoPill}
      </header>
      <div className="pb" ref={body} tabIndex={-1}>
        {state.error && state.error !== 'wrong_pin' && state.tab === 'call' ? <ErrorAlert code={state.error} title={t('err_call_h')} onDismiss={actions.dismissError} /> : null}{/* wrong_pin shows inside the PIN pad */}
        {content}
      </div>
    </section>
  );
}
