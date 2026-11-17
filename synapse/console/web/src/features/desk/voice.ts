/**
 * The seam for joining a voice call's audio. The console bundle does not import livekit-client yet (it is
 * not installed in every checkout), so the default join refuses plainly. The customer page's join
 * (customer/src/transport/livekit.ts) is the model: connect, then enable the microphone.
 * Wire a real join by passing `joinVoice` to DeskScreen.
 */
export interface VoiceSession {
  leave(): Promise<void>;
}

export type JoinVoice = (url: string, token: string) => Promise<VoiceSession>;

export class VoiceError extends Error {
  constructor(readonly reason: 'not_wired' | 'denied' | 'failed') {
    super(reason);
    this.name = 'VoiceError';
  }
}

export const unwiredJoin: JoinVoice = () => Promise.reject(new VoiceError('not_wired'));
