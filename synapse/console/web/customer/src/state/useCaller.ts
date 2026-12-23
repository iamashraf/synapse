import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react';
import { DIALED, initial, isActive, reduce, type State } from './machine';
import { TransportError, type CallerTransport, type Channel, type KeypadInput, type LineInfo, type SecretKind } from '../transport/types';

export interface Actions {
  chooseLine: (key: string) => void;
  setDial: (value: string) => void;
  setTab: (tab: Channel) => void;
  startCall: (toNumber?: string) => Promise<void>;
  /** Starts a chat session on the first message. Resolves true when the message was sent. */
  sendMessage: (text: string) => Promise<boolean>;
  submitSecret: (kind: SecretKind, value: string) => Promise<boolean>;
  speakSecret: (kind: SecretKind, clip: ArrayBuffer) => Promise<void>;
  keypad: (input: KeypadInput) => Promise<void>;
  switchTo: (to: Channel) => Promise<void>;
  mute: (on: boolean) => Promise<void>;
  hangup: () => Promise<void>;
  cancelCall: () => Promise<void>;
  download: () => Promise<Blob | undefined>;
  forgetVoice: () => Promise<boolean>;
  sendFeedback: (rating: number, comment: string) => Promise<void>;
  newSession: () => void;
  dismissError: () => void;
  dismissWarn: () => void;
  dismissQueue: () => void;
}

/** Binds the reducer to a transport. Every failed request becomes a `failed` event carrying a code only. */
export function useCaller(transport: CallerTransport): { state: State; actions: Actions; lines: readonly LineInfo[] } {
  const [state, dispatch] = useReducer(reduce, initial);
  const [lines, setLines] = useState<readonly LineInfo[]>([]);
  const latest = useRef(state);
  useEffect(() => {
    latest.current = state;
  });
  useEffect(() => transport.subscribe(dispatch), [transport]);
  useEffect(() => {
    let live = true;
    void transport.lines().then((l) => { if (live) setLines(l); });
    return () => { live = false; };
  }, [transport]);
  const ticking = state.call === 'live' || state.call === 'hold' || state.call === 'agent';
  useEffect(() => {
    if (!ticking) return undefined;
    const id = setInterval(() => { dispatch({ type: 'tick' }); }, 1000);
    return () => { clearInterval(id); };
  }, [ticking]);

  const guard = useCallback(async (work: Promise<unknown>, start = false): Promise<boolean> => {
    try {
      await work;
      return true;
    } catch (error) {
      dispatch({ type: 'failed', code: error instanceof TransportError ? error.code : 'unavailable', ...(start ? { start } : {}) });
      return false;
    }
  }, []);

  const actions = useMemo<Actions>(() => {
    const switchTo = (to: Channel) => guard(transport.switchChannel(to)).then(() => undefined);
    const startDialled = async (ch: Channel, line: string, toNumber: string): Promise<boolean> => {
      try {
        await transport.start(ch, line, toNumber);
        return true;
      } catch (error) {
        // The gateway cannot tell an unknown number from an outage, so both read as "line not available", never the down page.
        const code = error instanceof TransportError && (error.code === 'expired' || error.code === 'rate' || error.code === 'too_many_calls') ? error.code : 'bad_request';
        dispatch({ type: 'failed', code });
        return false;
      }
    };
    return {
      chooseLine: (key) => { dispatch({ type: 'line', key }); },
      setDial: (value) => { dispatch({ type: 'dial', value }); },
      setTab: (tab) => { dispatch({ type: 'tab', tab }); },
      async startCall(toNumber) {
        const s = latest.current;
        dispatch({ type: 'call_requested' });
        const n = toNumber ?? s.dial.trim(); // every Call button (the chat header's, a retry) calls the number dialed above
        if (isActive(s)) await switchTo('call');
        else if (n === '') await guard(transport.start('call', s.line), true);
        else if (!DIALED.test(n)) dispatch({ type: 'failed', code: 'bad_request' });
        else await startDialled('call', s.line, n);
      },
      async sendMessage(text) {
        const s = latest.current;
        dispatch({ type: 'tab', tab: 'chat' });
        if (!isActive(s)) {
          const n = s.dial.trim();
          if (n !== '' && !DIALED.test(n)) {
            dispatch({ type: 'failed', code: 'bad_request' });
            return false;
          }
          if (!(await (n === '' ? guard(transport.start('chat', s.line), true) : startDialled('chat', s.line, n)))) return false;
        }
        return guard(transport.send(text));
      },
      async submitSecret(kind, value) {
        return guard(transport.submitSecret(kind, value));
      },
      async speakSecret(kind, clip) {
        await guard(transport.speakSecret(kind, clip));
      },
      async keypad(input) {
        await guard(transport.keypad(input));
      },
      switchTo,
      async mute(on) {
        if (await guard(transport.mute(on))) dispatch({ type: 'muted', on });
      },
      async hangup() {
        await guard(transport.hangup());
      },
      async cancelCall() {
        if (await guard(transport.hangup())) dispatch({ type: 'new_session' });
      },
      async download() {
        try {
          return await transport.download();
        } catch (error) {
          dispatch({ type: 'failed', code: error instanceof TransportError ? error.code : 'unavailable' });
          return undefined;
        }
      },
      async forgetVoice() {
        try {
          await transport.forgetVoice();
          dispatch({ type: 'voice_forgotten' });
          return true;
        } catch (error) {
          if (error instanceof TransportError && error.code === 'expired') dispatch({ type: 'failed', code: 'expired' });
          return false;
        }
      },
      async sendFeedback(rating, comment) {
        if (await guard(transport.feedback(rating, comment))) dispatch({ type: 'feedback_sent' });
      },
      newSession: () => { dispatch({ type: 'new_session' }); },
      dismissError: () => { dispatch({ type: 'dismiss_error' }); },
      dismissWarn: () => { dispatch({ type: 'dismiss_warn' }); },
      dismissQueue: () => { dispatch({ type: 'dismiss_queue' }); },
    };
  }, [transport, guard]);

  return { state, actions, lines };
}
