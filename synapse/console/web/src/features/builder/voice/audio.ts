/** Pure audio helpers for builder voice input: downsample, cut utterances on silence, encode the WAV the console accepts. */
export const RATE = 16000;
const MAX = 30 * RATE; // the console's cap
const MIN = 0.3 * RATE;
const SILENCE = 1.2 * RATE;
const THRESHOLD = 0.015; // RMS of a 100 ms frame; room noise sits well below, speech well above

/** Box-average down to 16 kHz. Mic rates are 16, 44.1 or 48 kHz. */
export function downsample(input: Float32Array, rate: number): Float32Array {
  if (rate === RATE) return input;
  const ratio = rate / RATE;
  const out = new Float32Array(Math.floor(input.length / ratio));
  for (let i = 0; i < out.length; i++) {
    const a = Math.floor(i * ratio), b = Math.floor((i + 1) * ratio);
    let sum = 0;
    for (let j = a; j < b; j++) sum += input[j] ?? 0;
    out[i] = sum / (b - a);
  }
  return out;
}

const rms = (frame: Float32Array) => Math.sqrt(frame.reduce((s, x) => s + x * x, 0) / Math.max(frame.length, 1));

/** Cuts a 16 kHz stream into utterances: speech starts above the threshold, ends after 1.2 s of silence or at 30 s. */
export class Segmenter {
  private parts: Float32Array[] = [];
  private length = 0;
  private voiced = 0;
  private silent = 0;

  get speaking(): boolean { return this.length > 0; }

  push(frame: Float32Array): Float32Array | null {
    const loud = rms(frame) >= THRESHOLD;
    if (!loud && this.length === 0) return null;
    this.parts.push(frame.slice());
    this.length += frame.length;
    if (loud) { this.voiced += frame.length; this.silent = 0; } else this.silent += frame.length;
    if (this.silent >= SILENCE || this.length + frame.length > MAX) return this.flush();
    return null;
  }

  /** The utterance so far, or null when there is none worth sending. Resets. */
  flush(): Float32Array | null {
    const keep = this.voiced >= MIN;
    const out = new Float32Array(this.length);
    let at = 0;
    for (const p of this.parts) { out.set(p, at); at += p.length; }
    this.parts = []; this.length = 0; this.voiced = 0; this.silent = 0;
    return keep ? out : null;
  }
}

export function encodeWav(samples: Float32Array): Uint8Array {
  const wav = new Uint8Array(44 + samples.length * 2);
  const v = new DataView(wav.buffer);
  const text = (at: number, s: string) => { for (let i = 0; i < s.length; i++) wav[at + i] = s.charCodeAt(i); };
  text(0, 'RIFF'); v.setUint32(4, wav.length - 8, true); text(8, 'WAVEfmt ');
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, RATE, true); v.setUint32(28, RATE * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  text(36, 'data'); v.setUint32(40, samples.length * 2, true);
  samples.forEach((x, i) => { const c = Math.max(-1, Math.min(1, x)); v.setInt16(44 + i * 2, c < 0 ? c * 32768 : c * 32767, true); });
  return wav;
}

export function base64(bytes: Uint8Array): string {
  let s = '';
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}
