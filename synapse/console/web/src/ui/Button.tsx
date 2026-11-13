import { useId, type ComponentProps, type MouseEvent, type ReactNode } from 'react';
import { cx } from './cx';
import { Icon } from './Icon';
import type { IconName } from './icons';
import './Button.css';

type PlainVariant =
  | { readonly variant?: 'default' | 'primary' | 'quiet' | 'danger' | 'danger-solid'; readonly icon?: IconName }
  /** Eavesdropping actions: amber spine, their own icon and an "Audited" tag. */
  | { readonly variant: 'sensitive'; readonly icon: IconName };

type ButtonProps = PlainVariant &
  Omit<ComponentProps<'button'>, 'className' | 'children' | 'disabled' | 'type'> & {
    readonly children: ReactNode;
    readonly type?: 'button' | 'submit';
    readonly size?: 'md' | 'sm';
    /** Keeps the width and shows a spinner. Clicks are ignored while it is set. */
    readonly loading?: boolean;
    /**
     * The role allows this action but the current state does not. The button stays focusable
     * (aria-disabled), ignores clicks, and the reason shows beside it.
     */
    readonly disabledReason?: string;
  };

export function Button(props: ButtonProps) {
  const {
    children,
    variant = 'default',
    icon,
    type = 'button',
    size = 'md',
    loading = false,
    disabledReason,
    onClick,
    ...rest
  } = props;
  const reasonId = useId();
  const blocked = loading || disabledReason !== undefined;

  const handleClick = (event: MouseEvent<HTMLButtonElement>) => {
    if (blocked) {
      event.preventDefault();
      return;
    }
    onClick?.(event);
  };

  const button = (
    <button
      {...rest}
      type={type}
      className={cx('btn', variant !== 'default' && variant, size === 'sm' && 'sm', loading && 'loading')}
      aria-disabled={blocked || undefined}
      aria-busy={loading || undefined}
      aria-describedby={disabledReason === undefined ? rest['aria-describedby'] : reasonId}
      onClick={handleClick}
    >
      {icon && <Icon name={icon} />}
      {children}
      {variant === 'sensitive' && <span className="btn-audited">Audited</span>}
    </button>
  );

  if (disabledReason === undefined) return button;
  return (
    <>
      {button}
      <span id={reasonId} className="btn-reason sm t-warn">
        <Icon name="lock" size="sm" /> {disabledReason}
      </span>
    </>
  );
}
