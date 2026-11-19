import { useCallback, useEffect, useRef, useState } from 'react';
import type { ThreadMessage } from '@/ui';
import { newCallerTransport, TransportError, type CallerEvent, type Limit, type CallerTransport, type Channel, type EndReason, type FailureKind, type VerifyInput } from './callerTransport';
import { messages } from './messages';

export type Phase = 'ready' | 'connecting' | 'live' | 'switching' | 'ended' | 'problem';
export interface Target {
  readonly channel: Channel;
  readonly lineId: string;
  readonly lineName: string;
  readonly customer: string;
}
export interface Problem {
  readonly kind: FailureKind;
  readonly ref?: string | undefined;
  readonly limit?: Limit | undefined;
}

const FAR_SIDE: ReadonlySet<string> = new Set(['ai', 'you', 'person']);
const kindOf = (error: unknown): FailureKind => (error instanceof TransportError ? error.kind : 'service');
const limitOf = (error: unknown): Limit | undefined => (error instanceof TransportError ? error.limit : undefined);
const refOf = (error: unknown): string | undefined => (error instanceof TransportError ? error.ref : undefined);

/** All the caller page's state and its one transport. The page only renders this. */
export function useCaller() {
  const transport = useRef<CallerTransport | undefined>(undefined);
  const idle = useRef<CallerTransport | undefined>(undefined); // lists the callers on the ready form; the next start reuses it
  const [callers, setCallers] = useState<readonly string[] | undefined>();
  const unsubscribe = useRef<() => void>(() => undefined);
  const run = useRef(0);
  const muting = useRef(-1); // the run a mute is pending for
  const phaseRef = useRef<Phase>('ready');
  const startedAt = useRef(0);
  const [phase, setPhaseState] = useState<Phase>('ready');
  const [target, setTarget] = useState<Target | undefined>();
  const [channel, setChannel] = useState<Channel>('chat');
  const [switched, setSwitched] = useState(false);
  const [step, setStep] = useState(0);
  const [ref, setRef] = useState<string | undefined>();
  const [thread, setThread] = useState<readonly ThreadMessage[]>([]);
  const [typing, setTyping] = useState(false);
  const [person, setPerson] = useState<{ readonly name?: string | undefined; readonly at: number; readonly left?: true } | undefined>();
  const [muted, setMuted] = useState(false);
  const [muteError, setMuteError] = useState(false);
  const [mutePending, setMutePending] = useState(false);
  const [verified, setVerified] = useState(false);
  const [problem, setProblem] = useState<Problem | undefined>();
  const [switchError, setSwitchError] = useState(false);
  const [endReason, setEndReason] = useState<EndReason>('hangup');
  const [elapsed, setElapsed] = useState(0);
  const [since, setSince] = useState(0);
  const seq = useRef(0);
  const pending = useRef<{ id: string; text: string }[]>([]); // our sent lines the stream has not echoed yet

  const go = useCallback((next: Phase) => { phaseRef.current = next; setPhaseState(next); }, []);
  const append = useCallback((m: Omit<ThreadMessage, 'id'>) => { setThread((t) => [...t, { ...m, id: `m${String(++seq.current)}` }]); }, []);

  const finish = useCallback((reason: EndReason) => {
    if (phaseRef.current !== 'live' && phaseRef.current !== 'switching' && phaseRef.current !== 'connecting') return;
    setElapsed(Math.round((Date.now() - startedAt.current) / 1000));
    setEndReason(reason);
    setTyping(false);
    go('ended');
  }, [go]);

  const onEvent = useCallback((event: CallerEvent) => {
    switch (event.type) {
      case 'progress': setStep(event.step); break;
      // A cast or a bad server could still send another `from`; drop it rather than show it as our own line.
      case 'message': {
        const m = event.message;
        if (!FAR_SIDE.has(m.from)) break;
        // Our own echo replaces the pending line with the same text; the server's id (seq) takes over.
        const mine = m.from === 'you' ? pending.current.findIndex((p) => p.text === m.text) : -1;
        const pend = mine >= 0 ? pending.current.splice(mine, 1)[0] : undefined;
        setThread((t) => (pend ? t.map((x) => (x.id === pend.id ? m : x)) : [...t, m]));
        break;
      }
      case 'typing': setTyping(event.on); break;
      case 'personJoined':
        setPerson({ name: event.name, at: event.at });
        append({ from: 'system', icon: 'headset', text: messages.person.passed, at: event.at });
        append({ from: 'system', icon: 'headset', ...(event.name ? { name: event.name } : {}), text: messages.person.joinedLine(!!event.name), at: event.at });
        break;
      case 'personLeft':
        setPerson((p) => p && { ...p, left: true });
        append({ from: 'system', icon: 'headset', text: messages.person.left, at: event.at });
        break;
      case 'voiceLeg': append({ from: 'system', icon: 'phone', text: messages.call.voiceConnected, at: event.at }); break;
      case 'ended': finish(event.reason); break;
    }
  }, [append, finish]);

  const start = useCallback(async (next: Target) => {
    unsubscribe.current();
    const id = ++run.current;
    const t = idle.current ?? newCallerTransport();
    idle.current = undefined;
    transport.current = t;
    unsubscribe.current = t.subscribe((event) => { if (id === run.current) onEvent(event); });
    pending.current = [];
    setTarget(next); setChannel(next.channel); setSwitched(false); setStep(0); setThread([]); setTyping(false);
    setPerson(undefined); setMuted(false); setMuteError(false); setMutePending(false); setVerified(false); setProblem(undefined); setSwitchError(false);
    go('connecting');
    try {
      const made = await t.create(next.channel, next.lineId, next.customer);
      if (id !== run.current) return;
      if (phaseRef.current === 'ended') return;
      setRef(made.ref);
      startedAt.current = Date.now();
      setSince(startedAt.current);
      go('live');
    } catch (error) {
      if (id !== run.current) return;
      setProblem({ kind: kindOf(error), ref: refOf(error), limit: limitOf(error) });
      go('problem');
    }
  }, [go, onEvent]);

  const hangup = useCallback(async () => {
    try { await transport.current?.hangup(); } catch { /* the call is over either way */ }
    finish('hangup');
  }, [finish]);

  /** Stops a start that is still connecting and returns to the form. */
  const cancel = useCallback(() => {
    run.current += 1;
    void transport.current?.hangup().catch(() => undefined);
    go('ready');
  }, [go]);

  const reset = useCallback(() => { run.current += 1; unsubscribe.current(); go('ready'); }, [go]);

  const transmit = useCallback(async (id: string, text: string) => {
    try {
      await transport.current?.send(text);
    } catch (error) {
      pending.current = pending.current.filter((p) => p.id !== id);
      // The server's fixed refusal line (guard, ended call) is shown as a line, through UntrustedText.
      if (error instanceof TransportError && error.line) append({ from: 'system', icon: 'lock', name: error.line, text: '', at: Date.now() });
      const limit = limitOf(error);
      if (limit) append({ from: 'system', icon: 'alert', text: messages.chat.limit[limit], at: Date.now() });
      if (kindOf(error) === 'session') { setProblem({ kind: 'session', ref: refOf(error) }); go('problem'); return; }
      setThread((t) => t.map((m) => (m.id === id ? { ...m, failed: true } : m)));
    }
  }, [append, go]);

  const send = useCallback((text: string) => {
    const id = `m${String(++seq.current)}`;
    pending.current.push({ id, text });
    setThread((t) => [...t, { id, from: 'you', text, at: Date.now() }]);
    void transmit(id, text);
  }, [transmit]);

  const retry = useCallback((id: string) => {
    const text = thread.find((m) => m.id === id)?.text;
    if (text === undefined) return;
    setThread((t) => t.map((m) => (m.id === id ? { ...m, failed: false } : m)));
    void transmit(id, text);
  }, [thread, transmit]);

  const switchToCall = useCallback(async () => {
    const id = ++run.current;
    setSwitchError(false);
    go('switching');
    try {
      await transport.current?.switchToCall();
      if (id !== run.current) return;
      append({ from: 'system', icon: 'phone', text: messages.call.switchedLine, at: Date.now() });
      startedAt.current = Date.now();
      setSince(startedAt.current);
      setChannel('call'); setSwitched(true); setMuted(false);
      go('live');
    } catch {
      if (id !== run.current) return;
      setSwitchError(true);
      go('live');
    }
  }, [append, go]);

  const stay = useCallback(() => { run.current += 1; go('live'); }, [go]);

  // The state follows the transport: it flips only after the mic really changed.
  const setMute = useCallback(async (on: boolean) => {
    const t = transport.current;
    if (!t) { setMuteError(true); return; }
    const id = run.current;
    if (muting.current === id) return;
    muting.current = id;
    setMutePending(true);
    try { await t.mute(on); if (id === run.current) { setMuted(on); setMuteError(false); } } catch { if (id === run.current) setMuteError(true); } finally { if (muting.current === id) { muting.current = -1; setMutePending(false); } }
  }, []);

  const verify = useCallback(async (input: VerifyInput): Promise<boolean | 'unavailable' | 'codeSent'> => {
    // A session error means there was no call id, so no request went out; any other throw still counts as sent.
    const req = { sent: true };
    const { ok, unavailable, codeSent } = (await transport.current?.verify(input).catch((e: unknown) => { req.sent = !(e instanceof TransportError && e.kind === 'session'); return { ok: false, unavailable: undefined, codeSent: undefined }; })) ?? { ok: false, unavailable: undefined, codeSent: undefined };
    if (ok) setVerified(true);
    if (channel === 'chat') {
      if (input.pin && req.sent && !unavailable) append({ from: 'system', icon: 'lock', text: messages.chat.pinReceived, at: Date.now() });
      if (input.card_last4 && req.sent && !unavailable) append({ from: 'system', icon: 'lock', text: messages.chat.last4Received, at: Date.now() });
    }
    return unavailable ? 'unavailable' : codeSent ? 'codeSent' : ok;
  }, [append, channel]);

  const identity = useCallback(async () => (await transport.current?.identity?.().catch(() => undefined)) ?? undefined, []);

  useEffect(() => {
    if (phase !== 'ready') return;
    let live = true;
    const t = (idle.current ??= newCallerTransport());
    t.callers().then((n) => { if (live) setCallers(n); }, () => { if (live) setCallers([]); });
    return () => { live = false; };
  }, [phase]);

  // Leaving the page hangs up a call that is still open, so no room or chat is left running.
  useEffect(() => () => {
    run.current += 1;
    unsubscribe.current();
    if (phaseRef.current === 'live' || phaseRef.current === 'switching' || phaseRef.current === 'connecting') void transport.current?.hangup().catch(() => undefined);
  }, []);

  return { callers, phase, target, channel, switched, step, ref, thread, typing, person, muted, muteError, mutePending, verified, problem, switchError, endReason, elapsed, since, start, hangup, cancel, reset, send, retry, switchToCall, stay, setMute, verify, identity };
}
