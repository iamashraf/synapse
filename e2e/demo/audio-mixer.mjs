// Per-context audio mixer for the voice demos. Pass MIXER_INIT to kase.open(label, { initScript }).
// In the page it (1) replaces getUserMedia with a WebAudio source, so `say()` plays a WAV as this context's microphone (the launch flag
// CALLER_WAV is not used), (2) mixes that voice and every remote audio track into one stream recorded with MediaRecorder (Opus) from page load,
// (3) shows a 600 ms black overlay when the recorder starts (the sync marker for scripts/demo_mux.sh), (4) measures the remote level for turn-taking.
// Unverified against the :8901 page and livekit-client until a live dry run: that WebAudio hears the remote track and livekit accepts the mic.
import { readFileSync, writeFileSync } from 'node:fs';

export const MIXER_INIT = `(() => {
  if (window.top !== window) return;
  const ctx = new AudioContext(); ctx.resume().catch(() => {});
  const mix = ctx.createMediaStreamDestination(), mic = ctx.createMediaStreamDestination();
  const keep = ctx.createConstantSource(); keep.offset.value = 0; keep.connect(mic); keep.start(); // keeps packets flowing while nobody speaks
  const remote = ctx.createGain(), an = ctx.createAnalyser(); an.fftSize = 1024;
  remote.connect(mix); remote.connect(an);
  const M = (window.__mix = { t0: 0, says: [], heardMs: 0, lastLoud: 0, tracks: 0, chunks: [], mime: '' });
  navigator.mediaDevices.getUserMedia = async () => mic.stream.clone();
  const P = window.RTCPeerConnection;
  if (P) window.RTCPeerConnection = class extends P {
    constructor(...a) { super(...a);
      this.addEventListener('track', (e) => { if (e.track.kind !== 'audio') return;
        M.tracks++; ctx.createMediaStreamSource(new MediaStream([e.track])).connect(remote); });
    }
  };
  const buf = new Float32Array(an.fftSize);
  setInterval(() => { an.getFloatTimeDomainData(buf);
    let s = 0; for (const v of buf) s += v * v;
    if (Math.sqrt(s / buf.length) > 0.01) { M.lastLoud = Date.now(); M.heardMs += 100; }
  }, 100);
  M.say = async (b64, tag = '') => { // plays a wav as the microphone and into the recording; resolves when it ends
    await ctx.resume();
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    const src = ctx.createBufferSource(); src.buffer = await ctx.decodeAudioData(bytes.buffer);
    src.connect(mic); src.connect(mix);
    const start = Date.now(); src.start();
    await new Promise((r) => { src.onended = r; });
    M.says.push({ tag, start, end: Date.now() });
    return [start, Date.now()];
  };
  M.quietMs = () => (M.heardMs ? Date.now() - M.lastLoud : -1); // -1: the remote side has not spoken yet
  M.stop = () => (M.done ??= new Promise((res) => { // once: a second call gets the same result
    if (!M.rec) return res(null);
    M.rec.onstop = async () => {
      const blob = new Blob(M.chunks, { type: M.mime }), r = new FileReader();
      r.onloadend = () => res({ b64: String(r.result).split(',')[1], mime: M.mime, t0: M.t0, says: M.says });
      r.readAsDataURL(blob);
    };
    M.rec.stop();
  }));
  const start = () => {
    const rec = M.rec = new MediaRecorder(mix.stream, { mimeType: 'audio/webm;codecs=opus', audioBitsPerSecond: 32000 });
    M.mime = rec.mimeType;
    rec.ondataavailable = (d) => { if (d.data.size) M.chunks.push(d.data); };
    rec.onstart = () => { M.t0 = Date.now();
      const o = document.createElement('div'); // the sync marker: full-page black for 600 ms
      o.style.cssText = 'position:fixed;inset:0;background:#000;z-index:2147483647';
      document.documentElement.append(o); setTimeout(() => o.remove(), 600); };
    rec.start(1000);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();`;

// Plays a WAV as this context's microphone; resolves with page-clock { start, end } (epoch ms). tag labels it in call-audio.json ('id' gets muted).
export async function say(page, wavPath, tag = '') {
  const [start, end] = await page.evaluate(([b, t]) => window.__mix.say(b, t), [readFileSync(wavPath).toString('base64'), tag]);
  return { start, end };
}

// Resolves once the remote side has spoken after `sinceMs` (epoch) and has been quiet for `quietMs`.
export async function waitAgentTurn(page, sinceMs, { quietMs = 1500, timeout = 120000 } = {}) {
  await page.waitForFunction(([since, q]) => window.__mix.lastLoud > since && window.__mix.quietMs() >= q, [sinceMs, quietMs], { timeout, polling: 250 });
}

// Stops the recorder and writes <dir>/<name>.webm plus <name>.json ({ t0, says }, epoch ms: input for demo_mux.sh --mute-tag). Returns bytes (0: nothing recorded).
export async function saveCallAudio(page, dir, name = 'call-audio') {
  const got = await page.evaluate(() => window.__mix?.stop());
  if (!got) return 0;
  const buf = Buffer.from(got.b64, 'base64');
  writeFileSync(`${dir}/${name}.webm`, buf);
  writeFileSync(`${dir}/${name}.json`, JSON.stringify({ t0: got.t0, says: got.says }));
  return buf.length;
}
