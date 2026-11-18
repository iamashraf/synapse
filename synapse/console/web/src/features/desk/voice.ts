/**
 * The seam for joining a voice call's audio. DeskScreen takes a `JoinVoice`; the real one is
 * transport/livekit.ts, and fixture mode gets a fake (transport/index.ts).
 */
export interface VoiceSession {
  /** Mute or unmute the microphone. Rejects if the browser refuses. */
  setMuted: (on: boolean) => Promise<void>;
  /** Leave the room. Safe to call twice. */
  leave: () => Promise<void>;
}

/** `onLost` runs if the room closes without `leave()` being called. */
export type JoinVoice = (url: string, token: string, onLost: () => void) => Promise<VoiceSession>;

/** Joins the aside room (a supervisor's whisper) to listen only: no microphone is ever enabled. */
export type JoinAside = (url: string, token: string, onLost: () => void) => Promise<{ leave: () => Promise<void> }>;

export class VoiceError extends Error {
  constructor(readonly reason: 'denied' | 'failed') {
    super(reason);
    this.name = 'VoiceError';
  }
}
