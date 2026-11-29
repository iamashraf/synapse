import { describe, expect, it } from 'vitest';
import { Segmenter, base64, downsample, encodeWav, RATE } from './audio';

const tone = (seconds: number, level = 0.2) => Float32Array.from({ length: Math.round(seconds * RATE) }, (_, i) => (i % 2 ? level : -level));
const quiet = (seconds: number) => new Float32Array(Math.round(seconds * RATE));
/** Feeds audio in 100 ms frames, as the recorder does, and returns what the segmenter cut. */
const feed = (seg: Segmenter, ...parts: Float32Array[]) => {
  const out: Float32Array[] = [];
  for (const part of parts) {
    for (let i = 0; i < part.length; i += RATE / 10) {
      const cut = seg.push(part.subarray(i, i + RATE / 10));
      if (cut !== null) out.push(cut);
    }
  }
  return out;
};

describe('encodeWav', () => {
  it('writes the canonical 16 kHz mono PCM16 header the console checks', () => {
    const wav = encodeWav(Float32Array.from([0, 1, -1, 2]));
    const v = new DataView(wav.buffer);
    expect(new TextDecoder().decode(wav.subarray(0, 4))).toBe('RIFF');
    expect(new TextDecoder().decode(wav.subarray(8, 16))).toBe('WAVEfmt ');
    expect(v.getUint32(4, true)).toBe(wav.length - 8);
    expect([v.getUint16(20, true), v.getUint16(22, true), v.getUint32(24, true), v.getUint16(34, true)]).toEqual([1, 1, 16000, 16]);
    expect(v.getUint32(40, true)).toBe(8);
    expect([v.getInt16(44, true), v.getInt16(46, true), v.getInt16(48, true), v.getInt16(50, true)]).toEqual([0, 32767, -32768, 32767]); // clipped
  });

  it('base64 round-trips', () => {
    expect(atob(base64(Uint8Array.from([0, 255, 10])))).toBe('\u0000ÿ\n');
  });
});

describe('downsample', () => {
  it('averages 48 kHz down to 16 kHz', () => {
    expect(Array.from(downsample(Float32Array.from([1, 1, 1, 0, 0, 0]), 48000))).toEqual([1, 0]);
  });
  it('passes 16 kHz through', () => {
    const x = Float32Array.from([0.5]);
    expect(downsample(x, 16000)).toBe(x);
  });
});

describe('Segmenter', () => {
  it('ignores silence', () => {
    expect(feed(new Segmenter(), quiet(5))).toEqual([]);
  });

  it('cuts one utterance after 1.2 s of silence', () => {
    const seg = new Segmenter();
    const [cut, ...rest] = feed(seg, quiet(1), tone(2), quiet(2));
    expect(rest).toEqual([]);
    expect(cut?.length).toBeGreaterThanOrEqual(2 * RATE);
    expect(cut?.length).toBeLessThanOrEqual(3.5 * RATE);
  });

  it('keeps going through short pauses inside one utterance', () => {
    expect(feed(new Segmenter(), tone(1), quiet(0.5), tone(1), quiet(2))).toHaveLength(1);
  });

  it('drops a click shorter than 0.3 s', () => {
    expect(feed(new Segmenter(), tone(0.1), quiet(2))).toEqual([]);
  });

  it('cuts a long monologue at 30 s so every upload fits the cap', () => {
    const cuts = feed(new Segmenter(), tone(45), quiet(2));
    expect(cuts).toHaveLength(2);
    for (const c of cuts) expect(c.length).toBeLessThanOrEqual(30 * RATE);
  });

  it('flush hands over speech still in progress', () => {
    const seg = new Segmenter();
    feed(seg, tone(1));
    expect(seg.flush()?.length).toBe(RATE);
    expect(seg.flush()).toBeNull();
  });
});
