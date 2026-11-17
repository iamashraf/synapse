/** The only monitor file that imports livekit-client. Listen joins can only subscribe: the type has no microphone. */
import { fixtureMode } from '@/api';

export interface ListenRoom { readonly leave: () => Promise<void> }
export interface TalkRoom extends ListenRoom {
  /** Microphone on or off. It starts off; the first `true` is where the browser asks. Rejects if refused. */
  readonly setTalking: (on: boolean) => Promise<void>;
}
type OnLost = () => void;
export interface Joins {
  readonly listen: (url: string, token: string, onLost: OnLost) => Promise<ListenRoom>;
  /** Joins the aside room (the human agent's whisper channel) with the microphone off. */
  readonly talk: (url: string, token: string, onLost: OnLost) => Promise<TalkRoom>;
}

async function connect(url: string, token: string, onLost: OnLost): Promise<TalkRoom> {
  const { Room, RoomEvent, Track } = await import('livekit-client');
  const room = new Room();
  let leaving = false;
  room.on(RoomEvent.TrackSubscribed, (track) => { if (track.kind === Track.Kind.Audio) track.attach(); });
  room.on(RoomEvent.TrackUnsubscribed, (track) => { track.detach(); });
  room.on(RoomEvent.Disconnected, () => { if (!leaving) onLost(); });
  await room.connect(url, token, { autoSubscribe: true });
  return {
    setTalking: async (on) => { await room.localParticipant.setMicrophoneEnabled(on); },
    leave: async () => { leaving = true; await room.disconnect(); },
  };
}

const live: Joins = {
  listen: async (url, token, onLost) => { const { leave } = await connect(url, token, onLost); return { leave }; },
  talk: connect,
};
const fake: Joins = {
  listen: () => Promise.resolve({ leave: () => Promise.resolve() }),
  talk: () => Promise.resolve({ leave: () => Promise.resolve(), setTalking: () => Promise.resolve() }),
};

export const defaultJoins: Joins = fixtureMode ? fake : live;
