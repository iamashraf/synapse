import type { ReactNode } from 'react';
import { cx, Icon, toneClass, type IconName } from '@/ui';
import './Chrome.css';

const tones = { neutral: 'unverified', warning: 'warning', danger: 'danger' } as const;

/** A message that floats at the top of the canvas and takes no height from it. */
export function Strip({ tone, icon, children, actions }: { readonly tone: keyof typeof tones; readonly icon: IconName; readonly children: ReactNode; readonly actions?: ReactNode }) {
  return (
    <div className={cx('alert', 'flows-strip', toneClass(tones[tone]))} role={tone === 'danger' ? 'alert' : 'status'}>
      <Icon name={icon} />
      <div className="grow">{children}</div>
      {actions !== undefined && <div className="flows-strip-actions">{actions}</div>}
    </div>
  );
}
