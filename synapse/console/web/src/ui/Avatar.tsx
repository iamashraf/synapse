import { cx } from './cx';
import './Avatar.css';

export type Presence = 'online' | 'away' | 'offline';

type AvatarProps =
  | { readonly kind: 'person'; readonly name: string; readonly presence?: Presence; readonly size?: 'md' | 'lg' }
  /** AI specialists are 6 px squares, so they never pass for a person. */
  | { readonly kind: 'ai'; readonly name: string; readonly size?: 'md' | 'lg' };

export function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word.charAt(0).toUpperCase())
    .join('');
}

export function Avatar(props: AvatarProps) {
  const presence = props.kind === 'person' ? props.presence : undefined;
  const label =
    props.kind === 'ai'
      ? `${props.name}, AI specialist`
      : presence === undefined
        ? props.name
        : `${props.name}, ${presence}`;
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className={cx('av', props.kind === 'ai' && 'ai', props.size === 'lg' && 'lg', presence && `pres-${presence}`)}
    >
      {initials(props.name)}
    </span>
  );
}
