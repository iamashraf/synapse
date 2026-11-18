/** The only desk file that imports livekit-client (loaded on the first join). Microphone only: nothing else is published. */
import type { JoinAside, JoinVoice } from '../voice';
import { joinWith, type RoomPort } from './voiceSession';

export const joinLivekit: JoinVoice = async (url, token, onLost) => {
  const { Room, RoomEvent, Track } = await import('livekit-client');
  const room = new Room();
  room.on(RoomEvent.TrackSubscribed, (track) => {
    if (track.kind === Track.Kind.Audio) track.attach();
  });
  room.on(RoomEvent.TrackUnsubscribed, (track) => { track.detach(); });
  const port: RoomPort = {
    connect: async (u, t) => { await room.connect(u, t); },
    setMic: async (on) => { await room.localParticipant.setMicrophoneEnabled(on); },
    disconnect: () => room.disconnect(),
    onClosed: (cb) => { room.on(RoomEvent.Disconnected, cb); },
  };
  return joinWith(port, url, token, onLost);
};

/** The supervisor's whisper: subscribe only. Nothing here can publish. */
export const joinAsideLivekit: JoinAside = async (url, token, onLost) => {
  const { Room, RoomEvent, Track } = await import('livekit-client');
  const room = new Room();
  let leaving = false;
  room.on(RoomEvent.TrackSubscribed, (track) => { if (track.kind === Track.Kind.Audio) track.attach(); });
  room.on(RoomEvent.TrackUnsubscribed, (track) => { track.detach(); });
  room.on(RoomEvent.Disconnected, () => { if (!leaving) onLost(); });
  await room.connect(url, token);
  return { leave: async () => { leaving = true; await room.disconnect(); } };
};
