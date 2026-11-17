import { describe, expect, it, vi } from 'vitest';
import { VoiceError } from '../voice';
import { joinWith, type RoomPort } from './voiceSession';

function fakeRoom(over: Partial<RoomPort> = {}) {
  let closed: () => void = () => undefined;
  const room: RoomPort = {
    connect: vi.fn(() => Promise.resolve()),
    setMic: vi.fn(() => Promise.resolve()),
    disconnect: vi.fn(() => Promise.resolve()),
    onClosed: (cb) => { closed = cb; },
    ...over,
  };
  return { room, close: () => { closed(); } };
}

describe('joinWith', () => {
  it('connects with the given url and token, then turns the microphone on', async () => {
    const { room } = fakeRoom();
    await joinWith(room, 'ws://call.localhost:9980', 'tok', () => undefined);
    expect(room.connect).toHaveBeenCalledWith('ws://call.localhost:9980', 'tok');
    expect(room.setMic).toHaveBeenCalledWith(true);
  });
  it('mutes and unmutes through the microphone', async () => {
    const { room } = fakeRoom();
    const s = await joinWith(room, 'u', 't', () => undefined);
    await s.setMuted(true);
    expect(room.setMic).toHaveBeenLastCalledWith(false);
    await s.setMuted(false);
    expect(room.setMic).toHaveBeenLastCalledWith(true);
  });
  it('leaves once, even if asked twice', async () => {
    const { room } = fakeRoom();
    const s = await joinWith(room, 'u', 't', () => undefined);
    await s.leave();
    await s.leave();
    expect(room.disconnect).toHaveBeenCalledTimes(1);
  });
  it('a refused microphone disconnects and says denied', async () => {
    const { room } = fakeRoom({ setMic: () => Promise.reject(new Error('NotAllowedError')) });
    await expect(joinWith(room, 'u', 't', () => undefined)).rejects.toMatchObject({ reason: 'denied' });
    expect(room.disconnect).toHaveBeenCalledTimes(1);
  });
  it('a failed connect says failed and never asks for the microphone', async () => {
    const { room } = fakeRoom({ connect: () => Promise.reject(new Error('boom')) });
    const error: unknown = await joinWith(room, 'u', 't', () => undefined).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(VoiceError);
    expect(error).toMatchObject({ reason: 'failed' });
    expect(room.setMic).not.toHaveBeenCalled();
  });
  it('reports a room that closed on its own, but not one the agent left', async () => {
    const lost = vi.fn();
    const a = fakeRoom();
    await joinWith(a.room, 'u', 't', lost);
    a.close();
    expect(lost).toHaveBeenCalledTimes(1);
    const b = fakeRoom();
    const s = await joinWith(b.room, 'u', 't', lost);
    await s.leave();
    b.close();
    expect(lost).toHaveBeenCalledTimes(1);
  });
});
