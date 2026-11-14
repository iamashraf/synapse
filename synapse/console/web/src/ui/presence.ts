import type { IconName } from './icons';
import type { Tone } from './tone';

/** One tone and icon per presence state, shared by Team and Queue so the same state looks the same everywhere. */
export const presenceTone = {
  on_call: { tone: 'human', icon: 'headset' },
  wrap_up: { tone: 'warning', icon: 'flag' },
  ready: { tone: 'verified', icon: 'check' },
  not_ready: { tone: 'unverified', icon: 'pause' },
  offline: { tone: 'unverified', icon: 'phone-off' },
} as const satisfies Readonly<Record<string, { tone: Tone; icon: IconName }>>;
