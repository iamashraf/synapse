/** One spoken answer from the microphone, as 16 kHz mono PCM16 (what the assistant's speech-to-text reads). Nothing is kept after stop(). */
export const CLIP_RATE = 16000;
export const CLIP_MAX_MS = 8000; // call-state refuses a longer clip

export interface ClipRecording {
  /** Ends the recording, releases the microphone and returns the clip. */
  stop(): Promise<ArrayBuffer>;
}

/** Starts recording at once; `onLimit` fires when the clip reaches CLIP_MAX_MS. Rejects when the microphone is refused. */
export async function recordClip(onLimit: () => void): Promise<ClipRecording> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
  const rec = new MediaRecorder(stream);
  const chunks: Blob[] = [];
  rec.ondataavailable = (e) => { chunks.push(e.data); };
  const stopped = new Promise<void>((resolve) => { rec.onstop = () => { resolve(); }; });
  rec.start();
  const timer = setTimeout(onLimit, CLIP_MAX_MS);
  return {
    async stop() {
      clearTimeout(timer);
      if (rec.state !== 'inactive') rec.stop();
      await stopped;
      stream.getTracks().forEach((track) => { track.stop(); });
      const encoded = await new Blob(chunks).arrayBuffer();
      chunks.length = 0;
      const ctx = new AudioContext();
      try {
        const audio = await ctx.decodeAudioData(encoded);
        const frames = Math.min(Math.ceil(audio.duration * CLIP_RATE), (CLIP_RATE * CLIP_MAX_MS) / 1000);
        const off = new OfflineAudioContext(1, Math.max(frames, 1), CLIP_RATE); // resamples and mixes down to mono
        const src = off.createBufferSource();
        src.buffer = audio;
        src.connect(off.destination);
        src.start();
        const f32 = (await off.startRendering()).getChannelData(0);
        const pcm = new Int16Array(f32.length);
        for (let i = 0; i < f32.length; i++) pcm[i] = Math.max(-1, Math.min(1, f32[i] ?? 0)) * 0x7fff;
        return pcm.buffer;
      } finally {
        void ctx.close();
      }
    },
  };
}
