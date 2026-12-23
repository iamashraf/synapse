import { useId, type ComponentProps, type CSSProperties, type MouseEvent, type ReactNode } from 'react';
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

/** The real stages of a request: the button shows the current one over a bar that fills one stage at a time, never a made-up percent. */
export interface ButtonProgress {
  readonly steps: readonly string[];
  /** Index into steps. */
  readonly step: number;
  /** Other labels the button may show later. They are hidden but count for the width, so it never grows. */
  readonly reserve?: readonly string[];
}

type ButtonProps = PlainVariant &
  Omit<ComponentProps<'button'>, 'className' | 'children' | 'disabled' | 'type'> & {
    readonly children: ReactNode;
    readonly type?: 'button' | 'submit';
    readonly size?: 'md' | 'sm';
    /** Keeps the width and shows a spinner. Clicks are ignored while it is set. */
    readonly loading?: boolean;
    /** While loading, shows these stages instead of the label. The button is as wide as its longest stage, its label and any reserved label. */
    readonly progress?: ButtonProgress;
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
    progress,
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

  const showProgress = progress !== undefined && loading;
  const cell = (key: string, text: ReactNode, on: boolean) => <span key={key} className={cx('btn-prog-l', on && 'on')} {...(on ? {} : { 'aria-hidden': true })}>{text}</span>;
  const button = (
    <button
      {...rest}
      type={type}
      className={cx('btn', variant !== 'default' && variant, size === 'sm' && 'sm', loading && 'loading', showProgress && 'prog')}
      aria-disabled={blocked || undefined}
      aria-busy={loading || undefined}
      aria-describedby={disabledReason === undefined ? rest['aria-describedby'] : reasonId}
      onClick={handleClick}
    >
      {icon && <Icon name={icon} />}
      {progress === undefined ? children : (
        // The label, every stage and every reserved label share one grid cell, so the width is the widest and never changes on enter, leave or between stages.
        <span className="btn-prog">
          {showProgress && <span className="btn-prog-fill" style={{ '--prog': (progress.step + 1) / progress.steps.length } as CSSProperties} aria-hidden="true" />}
          {cell('label', children, !showProgress)}
          {progress.steps.map((s, i) => cell(`s${String(i)}`, s, showProgress && i === progress.step))}
          {progress.reserve?.map((s, i) => cell(`r${String(i)}`, s, false))}
        </span>
      )}
      {variant === 'sensitive' && <span className="btn-audited">{messages.audited}</span>}
    </button>
  );

  // The region stays mounted while a progress is given, so a screen reader hears the first stage as a change of text.
  const live = progress !== undefined && <span className="sr" role="status">{showProgress ? progress.steps[progress.step] : ''}</span>;
  if (disabledReason === undefined) return <>{button}{live}</>;
  if (reasonAs === 'tooltip') return <>{<Tooltip text={disabledReason}>{button}</Tooltip>}{live}</>;
  return (
    <>
      {button}
      {live}
      <span id={reasonId} className="btn-reason sm">
        <Icon name="lock" size="sm" /> {disabledReason}
      </span>
    </>
  );
}
