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
  /** Override the default: danger is an alert, the rest are statuses. Use alert for a failure the user must not miss. */
  readonly role?: 'alert' | 'status';
}

/** Inline alert. Errors use role="alert"; everything else is a polite status. */
export function Banner({ tone, title, children, action, role }: BannerProps) {
  return (
    <div className={cx('alert', toneClass(tone))} role={role ?? (tone === 'danger' ? 'alert' : 'status')}>
      <Icon name={toneIcon[tone]} />
      <div className="grow">
        <b>{title}</b> {children}
        {action !== undefined && <div className="alert-action row">{action}</div>}
      </div>
    </div>
  );
}
