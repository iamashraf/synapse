import { useId, type ComponentProps, type MouseEvent, type ReactNode } from 'react';
import { cx } from './cx';
import { Icon } from './Icon';
import { Tooltip } from './Tooltip';
import { messages } from './messages';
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
    /** Where the reason shows: `text` beside the button (default), or `tooltip` on hover and focus, for a bar with no room. */
    readonly reasonAs?: 'text' | 'tooltip';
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
    reasonAs = 'text',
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
      {variant === 'sensitive' && <span className="btn-audited">{messages.audited}</span>}
    </button>
  );

  if (disabledReason === undefined) return button;
  if (reasonAs === 'tooltip') return <Tooltip text={disabledReason}>{button}</Tooltip>;
  return (
    <>
      {button}
      <span id={reasonId} className="btn-reason sm">
        <Icon name="lock" size="sm" /> {disabledReason}
      </span>
    </>
  );
}
