import type { ReactNode } from 'react';
import { cx } from './cx';
import { Icon } from './Icon';
import { toneClass, toneIcon, type Tone } from './tone';
import './Banner.css';

interface BannerProps {
  readonly tone: Extract<Tone, 'verified' | 'warning' | 'danger' | 'ai' | 'unverified'>;
  /** Bold lead: say what happened. */
  readonly title: string;
  /** One sentence: say what to do next. */
  readonly children?: ReactNode;
  readonly action?: ReactNode;
}

/** Inline alert. Errors use role="alert"; everything else is a polite status. */
export function Banner({ tone, title, children, action }: BannerProps) {
  return (
    <div className={cx('alert', toneClass(tone))} role={tone === 'danger' ? 'alert' : 'status'}>
      <Icon name={toneIcon[tone]} />
      <div className="grow">
        <b>{title}</b> {children}
        {action !== undefined && <div className="alert-action row">{action}</div>}
      </div>
    </div>
  );
}
