/** The join/mute/leave state machine, written against a small port so it runs without livekit-client. */
import { VoiceError, type VoiceSession } from '../voice';

export interface RoomPort {
  connect: (url: string, token: string) => Promise<void>;
  /** Turns the microphone on or off. The first `true` is where the browser asks; it rejects if refused or missing. */
  setMic: (on: boolean) => Promise<void>;
  disconnect: () => Promise<void>;
  /** The room closed on its own (not through `disconnect`). */
  onClosed: (cb: () => void) => void;
}

export async function joinWith(room: RoomPort, url: string, token: string, onLost: () => void): Promise<VoiceSession> {
  let leaving = false;
  room.onClosed(() => { if (!leaving) onLost(); });
  const leave = async () => {
    if (leaving) return;
    leaving = true;
    await room.disconnect();
  };
  try {
    await room.connect(url, token);
  } catch {
    await leave();
    throw new VoiceError('failed');
  }
  try {
    await room.setMic(true);
  } catch {
    await leave();
    throw new VoiceError('denied');
  }
  return { setMuted: (on) => room.setMic(!on), leave };
}
