import type { ComponentProps } from 'react';
import { cx } from './cx';
import { Icon } from './Icon';
import type { IconName } from './icons';
import { Tooltip } from './Tooltip';
import './Button.css';

type IconButtonProps = Omit<ComponentProps<'button'>, 'className' | 'children' | 'type' | 'aria-label'> & {
  readonly icon: IconName;
  /** Required: it is the accessible name and the tooltip. */
  readonly label: string;
  readonly variant?: 'quiet' | 'default';
  /** For toggles such as mute and hold. */
  readonly pressed?: boolean;
  /** Where its tooltip opens (the top bar opens it along the bar, not over the page). */
  readonly tipSide?: 'top' | 'bottom' | 'right' | 'left';
};

export function IconButton({ icon, label, variant = 'quiet', pressed, tipSide = 'bottom', ...rest }: IconButtonProps) {
  return (
    <Tooltip text={label} side={tipSide}>
      <button
        {...rest}
        type="button"
        className={cx('btn', 'icon', variant === 'quiet' && 'quiet')}
        aria-label={label}
        aria-pressed={pressed}
      >
        <Icon name={icon} />
      </button>
    </Tooltip>
  );
}
