import { fixtureMode } from '@/api';
import type { JoinVoice } from '../voice';
import { joinLivekit } from './livekit';

/** Fixture mode has no LiveKit server: a fake that joins at once. */
const fixtureJoin: JoinVoice = () => Promise.resolve({ setMuted: () => Promise.resolve(), leave: () => Promise.resolve() });

export const defaultJoin: JoinVoice = fixtureMode ? fixtureJoin : joinLivekit;
