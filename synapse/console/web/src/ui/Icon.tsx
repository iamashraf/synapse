import { cx } from './cx';
import { iconPaths, type IconName } from './icons';

interface IconProps {
  readonly name: IconName;
  readonly size?: 'sm' | 'md' | 'lg';
}

/** Decorative icon. The word next to it (or the button's aria-label) carries the meaning. */
export function Icon({ name, size = 'md' }: IconProps) {
  return (
    <svg
      className={cx('ic', size !== 'md' && size)}
      viewBox="0 0 24 24"
      aria-hidden="true"
      focusable="false"
    >
      <path d={iconPaths[name]} />
    </svg>
  );
}
