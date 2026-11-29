/* eslint-disable @typescript-eslint/no-deprecated -- ScriptProcessorNode, see the shortcut note in openMic */
import { Segmenter, downsample, encodeWav } from './audio';

/** Browser glue for builder voice input. jsdom has none of these APIs, so tests mock this module. */
export interface MicEvents {
  readonly onSpeaking: (speaking: boolean) => void;
  readonly onUtterance: (wav: Uint8Array) => void;
}
export interface Mic { readonly stop: () => void }
export type MicFailure = 'denied' | 'unsupported' | 'error';

export class MicError extends Error {
  constructor(readonly kind: MicFailure) { super(kind); }
}

/** Asks for the microphone (only ever from a click) and cuts what it hears into WAV utterances. Audio stays in this tab's memory. */
export async function openMic(events: MicEvents): Promise<Mic> {
  if ((navigator.mediaDevices as MediaDevices | undefined) === undefined) throw new MicError('unsupported'); // undefined outside a secure context
  let stream: MediaStream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
  } catch (e) {
    throw new MicError(e instanceof DOMException && (e.name === 'NotAllowedError' || e.name === 'SecurityError') ? 'denied' : 'error');
  }
  let ctx: AudioContext, source: MediaStreamAudioSourceNode;
  try {
    ctx = new AudioContext();
    source = ctx.createMediaStreamSource(stream);
    if (ctx.state === 'suspended') await ctx.resume(); // the click's activation can be spent by the permission prompt
    if (ctx.state !== 'running') throw new Error('audio context not running');
  } catch {
    for (const t of stream.getTracks()) t.stop(); // never leave the mic on when the graph fails
    throw new MicError('error');
  }
  // shortcut: ScriptProcessorNode is deprecated, but an AudioWorklet module would need a script-src change in the CSP; upgrade if browsers drop it
  const node = ctx.createScriptProcessor(4096, 1, 1);
  const mute = ctx.createGain();
  mute.gain.value = 0;
  const seg = new Segmenter();
  let speaking = false;
  const emit = (cut: Float32Array | null) => { if (cut !== null) events.onUtterance(encodeWav(cut)); };
  node.onaudioprocess = (e) => {
    emit(seg.push(downsample(e.inputBuffer.getChannelData(0), ctx.sampleRate)));
    if (seg.speaking !== speaking) { speaking = seg.speaking; events.onSpeaking(speaking); }
  };
  source.connect(node); node.connect(mute); mute.connect(ctx.destination);
  return {
    stop: () => {
      node.onaudioprocess = null;
      source.disconnect(); node.disconnect(); mute.disconnect();
      for (const t of stream.getTracks()) t.stop();
      void ctx.close();
      emit(seg.flush());
      if (speaking) events.onSpeaking(false);
    },
  };
}
