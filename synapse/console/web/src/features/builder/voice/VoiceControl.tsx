import { useEffect, useRef, useState, type RefObject } from 'react';
import { endpoints, isApiError, request } from '@/api';
import { Button } from '@/ui';
import { messages } from '../messages';
import { base64 } from './audio';
import { MicError, openMic, type Mic } from './mic';

const m = messages.voice;
type State = 'off' | 'asking' | 'listening';
type Notice = 'denied' | 'unsupported' | 'failed' | 'unconfigured' | 'down' | 'busy' | 'missed';
// past the console's 45 s Whisper deadline (transcribe_api.DEADLINE) with room for a console stalled by host load (30 s seen live):
// the console always answers first, so a slow Whisper is never shown as "missed"
const TRANSCRIBE_TIMEOUT_MS = 90_000;

/** The mic toggle in the builder composer. Each utterance becomes text for `onText`; nothing else leaves here.
 * The parent remounts it (key) when the chat closes, and unmounting releases the microphone. */
export function VoiceControl({ disabledReason, waiting, onText, onActive, escapeScope, short = false }: {
  /** Short visible words (Voice, Stop voice) for a tight row; the accessible name stays the full one. */
  readonly short?: boolean;
  readonly disabledReason?: string | undefined;
  readonly waiting: number;
  readonly onText: (text: string) => void;
  readonly onActive?: ((on: boolean) => void) | undefined;
  /** Escape stops voice only when it comes from inside this element: elsewhere it belongs to whatever else handles it (a dock). */
  readonly escapeScope?: RefObject<HTMLElement | null> | undefined;
}) {
  const [state, setState] = useState<State>('off');
  const [speaking, setSpeaking] = useState(false);
  const [busy, setBusy] = useState(0);
  const [notice, setNotice] = useState<Notice | null>(null);
  const mic = useRef<Mic | null>(null);
  const live = useRef(true);
  const said = useRef(onText);
  const active = useRef(onActive);
  useEffect(() => { said.current = onText; active.current = onActive; });

  const stop = () => {
    mic.current?.stop();
    mic.current = null;
    setState('off'); setSpeaking(false); active.current?.(false);
  };

  const order = useRef<Promise<void>>(Promise.resolve());
  // one transcription at a time, so the text keeps the order it was spoken in
  const heard = (wav: Uint8Array) => { setBusy((n) => n + 1); order.current = order.current.then(() => transcribe(wav)); };
  const transcribe = async (wav: Uint8Array) => {
    try {
      const { text } = await request(endpoints.assistantTranscribe, { body: { audio: base64(wav) }, timeoutMs: TRANSCRIBE_TIMEOUT_MS });
      if (!live.current) return;
      if (text.trim() === '') setNotice('missed'); // silence or noise: the server dropped it
      else { setNotice(null); said.current(text.trim()); }
    } catch (e) {
      if (!live.current) return;
      if (isApiError(e) && e.code === 'not_configured') { stop(); setNotice('unconfigured'); }
      // a request that got no answer is the server's trouble, not silence: never "missed"
      else if (isApiError(e) && (e.status === 503 || e.kind === 'timeout' || e.kind === 'network')) setNotice('down');
      else setNotice(isApiError(e) && e.status === 429 ? 'busy' : 'missed');
    } finally {
      if (live.current) setBusy((n) => n - 1);
    }
  };

  const begin = async () => {
    setNotice(null); setState('asking');
    try {
      const opened = await openMic({ onSpeaking: setSpeaking, onUtterance: heard });
      if (!live.current) { opened.stop(); return; }
      mic.current = opened;
      setState('listening'); active.current?.(true);
    } catch (e) {
      if (!live.current) return;
      setState('off');
      setNotice(e instanceof MicError ? (e.kind === 'error' ? 'failed' : e.kind) : 'failed');
    }
  };

  // StrictMode mounts, unmounts and mounts again: set live on every mount, not only at creation
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; mic.current?.stop(); mic.current = null; active.current?.(false); };
  }, []);
  useEffect(() => {
    if (state !== 'listening') return undefined;
    const esc = (e: KeyboardEvent) => {
      const scope = escapeScope?.current;
      if (e.key === 'Escape' && !e.defaultPrevented && (scope == null || (e.target instanceof Node && scope.contains(e.target)))) stop();
    };
    document.addEventListener('keydown', esc);
    return () => { document.removeEventListener('keydown', esc); };
  }, [state, escapeScope]);

  const on = state !== 'off';
  const status = state === 'asking' ? m.asking
    : state === 'listening' ? (busy > 0 ? m.transcribing : speaking ? m.hearing : m.listening)
    : busy > 0 ? m.transcribing : '';
  return (
    <div className="builder-voice">
      <Button
        icon={on ? 'mic-off' : 'mic'}
        aria-pressed={on}
        {...(short ? { 'aria-label': on ? m.stop : m.start, reasonAs: 'tooltip' as const } : {})}
        loading={state === 'asking'}
        onClick={() => { if (on) stop(); else void begin(); }}
        {...(disabledReason !== undefined ? { disabledReason } : {})}
      >
        {short ? (on ? m.stopShort : m.startShort) : on ? m.stop : m.start}
      </Button>
      <div role="status" aria-label={m.label} className="sm builder-voice-status" data-speaking={speaking || undefined}>
        {status}{waiting > 0 && <> {m.waiting(waiting)}</>}
        {notice !== null && <span className="builder-voice-notice">{m[notice]}</span>}
      </div>
    </div>
  );
}
