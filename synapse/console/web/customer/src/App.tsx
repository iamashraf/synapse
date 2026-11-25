import { lazy, Suspense, useEffect, type KeyboardEvent } from 'react';
import { CallPanel } from './features/call/CallPanel';
import { ChatPanel } from './features/chat/ChatPanel';
import { ForgetVoice } from './features/privacy/ForgetVoice';
import { Expired, Unavailable } from './features/session/Banners';
import { t } from './messages';
import { useCaller } from './state/useCaller';
import type { State } from './state/machine';
import type { CallerTransport, Channel, DemoPhone, Tier } from './transport/types';
import { Icon, Sprite } from './ui/Icon';
import { Pill } from './ui/parts';
import '../../fonts/plex.css';
import './styles/tokens.css';
import './styles/caller.css';

// Present only in a build with VITE_DEMO_PHONE=1: otherwise the condition is false at build time and the module is dropped.
const DemoPhonePanel = import.meta.env.VITE_DEMO_PHONE === '1' ? lazy(() => import('./features/phone/DemoPhonePanel')) : undefined;

const TIER = {
  none: { tone: '', icon: 'unlock', label: 'v_none', why: 'v_none_why' },
  voice_verified: { tone: 'warning', icon: 'shield', label: 'v_voice', why: 'v_voice_why' },
  strong_verified: { tone: 'verified', icon: 'shield', label: 'v_strong', why: 'v_strong_why' },
} as const satisfies Record<Tier, { tone: string; icon: string; label: string; why: string }>;

/** The one line a screen reader hears when the state changes. */
function announcement(s: State): string {
  if (s.page === 'down') return t('live_down');
  if (s.page === 'expired') return t('live_exp');
  if (s.forgot) return t('live_forgot');
  if (s.mode === 'chat' && s.agent) return t('live_chat_agent', s.agent);
  if (s.mode === 'chat' && s.queue) return t('live_queue');
  if (s.expect === 'pin') return t('live_pin');
  const calls = { perm: 'live_perm', denied: 'live_denied', connecting: 'live_connecting', live: 'live_live', hold: 'live_hold', recon: 'live_recon', ended: 'live_ended' } as const;
  if (s.call === 'agent') return t('live_agent', s.agent ?? '');
  return s.call === 'idle' ? '' : t(calls[s.call]);
}

export function App({ transport, demoPhone }: { transport: CallerTransport; demoPhone?: DemoPhone | undefined }) {
  const { state, actions, lines } = useCaller(transport);
  const expired = state.page === 'expired';
  const down = state.page === 'down';
  const tier = TIER[state.tier];

  useEffect(() => {
    document.title = `${t('hd_help')} - ${t('brand')}`;
  }, []);

  const onTabKey = (e: KeyboardEvent) => {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    const next: Channel = state.tab === 'call' ? 'chat' : 'call';
    actions.setTab(next);
    document.getElementById(`tab-${next}`)?.focus();
  };

  const phoneSlot = DemoPhonePanel && demoPhone ? <Suspense fallback={null}><DemoPhonePanel phone={demoPhone} /></Suspense> : null;

  return (
    <>
      <Sprite />
      <a className="skip" href="#main">{t('skip')}</a>
      <header className="hd">
        <div className="hdin">
          <div className="brand"><span className="mark" aria-hidden="true">S</span><span>{t('brand')}</span></div>
          <p className="help"><b>{t('hd_help')}</b></p>
        </div>
      </header>
      <main className="wrap" id="main">
        <div className="hero">
          <h1>{t('hero_h')}</h1>
          <p>{t('hero_p')}</p>
        </div>
        {down ? <Unavailable onCheck={actions.newSession} /> : null}
        <div className="strip">
          <span role="status" aria-label={t('v_label')}>
            <Pill tone={tier.tone} icon={tier.icon}>{t(tier.label)}</Pill>
          </span>
          <span className="why">{t(tier.why)}</span>
        </div>
        {expired ? (
          <Expired onRestart={actions.newSession} />
        ) : (
          <>
            <div className="tabs" role="tablist" onKeyDown={onTabKey}>
              {(['call', 'chat'] as const).map((tab) => (
                <button
                  key={tab} type="button" role="tab" id={`tab-${tab}`} aria-selected={state.tab === tab} aria-controls={tab}
                  tabIndex={state.tab === tab ? 0 : -1} onClick={() => { actions.setTab(tab); }}
                >
                  <Icon name={tab === 'call' ? 'phone' : 'chat'} />{t(tab === 'call' ? 'tab_call' : 'tab_chat')}
                </button>
              ))}
            </div>
            <div className="panels" data-tab={state.tab}>
              <CallPanel state={state} actions={actions} lines={lines} down={down} />
              <ChatPanel state={state} actions={actions} down={down} phoneSlot={phoneSlot} />
            </div>
            {state.voice === null && !state.forgot ? null : <ForgetVoice allowed={state.tier === 'strong_verified'} done={state.forgot} off={state.voice === 'not_enrolled' || state.voice === 'opted_out'} onForget={actions.forgetVoice} />}
          </>
        )}
      </main>
      <footer className="ft">{t('ft')}</footer>
      <div className="sr" role="status" aria-live="polite">{announcement(state)}</div>
    </>
  );
}
