/** The only simulator file that imports livekit-client (loaded on the first join). Microphone only: nothing else is published. */
export class MicDeniedError extends Error {
  constructor() {
    super('mic_denied');
    this.name = 'MicDeniedError';
  }
}

export interface RoomHandle {
  setMuted(on: boolean): Promise<void>;
  leave(): Promise<void>;
}

/** `onLost` runs when the room closes without `leave` being asked for. Rejects with MicDeniedError when the browser refuses the microphone. */
export type JoinRoom = (url: string, token: string, onLost: () => void) => Promise<RoomHandle>;

export const joinRoom: JoinRoom = async (url, token, onLost) => {
  const { Room, RoomEvent, Track } = await import('livekit-client');
  const room = new Room();
  let leaving = false;
  room.on(RoomEvent.TrackSubscribed, (track) => { if (track.kind === Track.Kind.Audio) track.attach(); });
  room.on(RoomEvent.TrackUnsubscribed, (track) => { track.detach(); });
  room.on(RoomEvent.Disconnected, () => { if (!leaving) onLost(); });
  const bail = async (error: unknown): Promise<never> => { leaving = true; await room.disconnect(); throw error; };
  try { await room.connect(url, token); } catch (error) { return bail(error); }
  try { await room.localParticipant.setMicrophoneEnabled(true); } catch { return bail(new MicDeniedError()); } // the browser asks here
  return {
    setMuted: async (on) => { await room.localParticipant.setMicrophoneEnabled(!on); },
    leave: async () => { leaving = true; await room.disconnect(); },
  };
};
