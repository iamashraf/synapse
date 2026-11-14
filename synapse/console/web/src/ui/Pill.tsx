import type { ReactNode } from 'react';
import { cx } from './cx';
import { Icon } from './Icon';
import type { IconName } from './icons';
import { toneClass, toneIcon, type Tone } from './tone';
import './Pill.css';

/** Longer labels may wrap; short ones stay on one line. */
const SHORT_LABEL = 24;

interface PillProps {
  readonly tone: Tone;
  /** The word. A status is always colour, icon and word. */
  readonly children: ReactNode;
  readonly emphasis?: 'tint' | 'solid';
  /** Overrides the tone's default icon. */
  readonly icon?: IconName;
}

export function Pill({ tone, children, emphasis = 'tint', icon }: PillProps) {
  return (
    <span className={cx('pill', toneClass(tone), emphasis === 'solid' && 'solid', typeof children === 'string' && children.length > SHORT_LABEL && 'wrap')}>
      <Icon name={icon ?? toneIcon[tone]} size="sm" />
      {children}
    </span>
  );
}

interface BadgeProps {
  readonly count: number;
}

/** Round neutral count, capped at 99+. Put it inside the accessible name of its parent ("Calls, 24"). */
export function Badge({ count }: BadgeProps) {
  return <span className="cnt">{count > 99 ? '99+' : count}</span>;
}
