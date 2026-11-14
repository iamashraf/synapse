import type { IconName } from './icons';
import './tone.css';

/** The semantic set (design language 3.2). Each tone is a colour, an icon and a word. */
export type Tone = 'verified' | 'unverified' | 'ai' | 'human' | 'warning' | 'danger' | 'locked' | 'live';

export const toneIcon: Readonly<Record<Tone, IconName>> = {
  verified: 'shield-check',
  unverified: 'unlock',
  ai: 'bot',
  human: 'headset',
  warning: 'alert',
  danger: 'x',
  locked: 'lock',
  live: 'phone',
};

export function toneClass(tone: Tone): string {
  return `tone-${tone}`;
}
