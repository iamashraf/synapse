import type { ButtonHTMLAttributes, ReactNode } from 'react';
import { Icon, type IconName } from './Icon';

export type Tone = '' | 'verified' | 'ai' | 'human' | 'warning' | 'danger' | 'live';

export function Pill({ tone = '', icon, children }: { tone?: Tone; icon: IconName; children: ReactNode }) {
  return (
    <span className={`pill ${tone}`.trim()}>
      <Icon name={icon} small />
      {children}
    </span>
  );
}

/** `disabled` keeps the button focusable and explains itself through aria-disabled, like the mockup. */
export function Btn({ variant = '', icon, small = false, disabled = false, onClick, children, ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: 'primary' | 'end' | 'dangerbtn' | ''; icon?: IconName; small?: boolean }) {
  return (
    <button
      type="button"
      {...rest}
      className={`btn ${variant} ${small ? 'sm' : ''}`.replace(/\s+/g, ' ').trim()}
      aria-disabled={disabled || undefined}
      onClick={disabled ? undefined : onClick}
    >
      {icon ? <Icon name={icon} /> : null}
      {children}
    </button>
  );
}

export function Alert({ tone = '', icon, role, title, className = '', children, actions }: { tone?: '' | 'warning' | 'danger' | 'verified'; icon: IconName; role?: 'alert' | 'status'; title?: string; className?: string; children?: ReactNode; actions?: ReactNode }) {
  return (
    <div className={`alert ${tone} ${className}`.replace(/\s+/g, ' ').trim()} role={role}>
      <Icon name={icon} />
      <div className="grow">
        {title ? <b>{title}</b> : null}
        {children}
        {actions ? <div className="acts">{actions}</div> : null}
      </div>
    </div>
  );
}
