/** The only file that imports livekit-client. Microphone only: nothing else is published. */
import { ParticipantKind, Room, RoomEvent, Track } from 'livekit-client';
import type { Expect } from './types';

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
  /** The agent says which input it waits for: `pin` opens the pad, `null` closes it. */
  readonly onExpect: (kind: Expect) => void;
  /** The room closed without the page asking for it. */
  readonly onLost: () => void;
}

export interface RoomHandle {
  setMuted(on: boolean): Promise<void>;
  leave(): Promise<void>;
}

export type JoinRoom = (url: string, token: string, hooks: RoomHooks) => Promise<RoomHandle>;

/** What the agent's `synapse.expect` attribute asks for. Only the agent participant is trusted (a caller or a human in the room can set its own
 *  attributes too). `undefined`: not this attribute or not the agent. Any value but `pin` means none. */
export function expectFrom(kind: ParticipantKind, attributes: Readonly<Record<string, string>>): Expect | undefined {
  if (kind !== ParticipantKind.AGENT || !('synapse.expect' in attributes)) return undefined;
  return attributes['synapse.expect'] === 'pin' ? 'pin' : null;
}

export const joinRoom: JoinRoom = async (url, token, hooks) => {
  const room = new Room();
  let leaving = false;
  room.on(RoomEvent.Reconnecting, hooks.onReconnecting);
  room.on(RoomEvent.Reconnected, hooks.onReconnected);
  room.on(RoomEvent.Disconnected, () => {
    if (!leaving) hooks.onLost();
  });
  room.on(RoomEvent.ParticipantAttributesChanged, (changed, participant) => {
    const kind = expectFrom(participant.kind, changed);
    if (kind !== undefined) hooks.onExpect(kind);
  });
  room.on(RoomEvent.ParticipantDisconnected, (participant) => {
    if (participant.kind === ParticipantKind.AGENT) hooks.onExpect(null); // its attributes vanish with it, with no change event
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
  room.remoteParticipants.forEach((p) => { // an agent that set it before this join (a rejoin): its attribute is not a change
    const kind = expectFrom(p.kind, p.attributes);
    if (kind !== undefined) hooks.onExpect(kind);
  });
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
