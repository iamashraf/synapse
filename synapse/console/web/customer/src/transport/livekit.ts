/** The only file that imports livekit-client. Microphone only: nothing else is published. */
import { Room, RoomEvent, Track } from 'livekit-client';

export class MicDeniedError extends Error {
  constructor() {
    super('mic_denied');
    this.name = 'MicDeniedError';
  }
}

export interface RoomHooks {
  readonly onMicGranted: () => void;
  readonly onConnected: () => void;
  readonly onReconnecting: () => void;
  readonly onReconnected: () => void;
  /** The room closed without the page asking for it. */
  readonly onLost: () => void;
}

export interface RoomHandle {
  setMuted(on: boolean): Promise<void>;
  leave(): Promise<void>;
}

export type JoinRoom = (url: string, token: string, hooks: RoomHooks) => Promise<RoomHandle>;

export const joinRoom: JoinRoom = async (url, token, hooks) => {
  const room = new Room();
  let leaving = false;
  room.on(RoomEvent.Reconnecting, hooks.onReconnecting);
  room.on(RoomEvent.Reconnected, hooks.onReconnected);
  room.on(RoomEvent.Disconnected, () => {
    if (!leaving) hooks.onLost();
  });
  room.on(RoomEvent.TrackSubscribed, (track) => {
    if (track.kind === Track.Kind.Audio) track.attach();
  });
  const bail = async (error: unknown): Promise<never> => {
    leaving = true;
    await room.disconnect();
    throw error;
  };
  try {
    await room.connect(url, token);
  } catch (error) {
    return bail(error);
  }
  try {
    await room.localParticipant.setMicrophoneEnabled(true); // the browser asks for the microphone here
  } catch {
    return bail(new MicDeniedError());
  }
  hooks.onMicGranted();
  hooks.onConnected();
  return {
    setMuted: async (on) => {
      await room.localParticipant.setMicrophoneEnabled(!on);
    },
    leave: async () => {
      leaving = true;
      await room.disconnect();
    },
  };
};
