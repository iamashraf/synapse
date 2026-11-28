import { useState } from 'react';
import { Pill, UntrustedText, formatDate, formatDateTime, formatDurationWords, timeMs } from '@/ui';
import { messages, roleWord } from './messages';
import { ROLE_ORDER, type UserItem } from './queries';

export const rolesText = (roles: readonly string[]): string =>
  [...roles].sort((a, b) => ROLE_ORDER.indexOf(b as (typeof ROLE_ORDER)[number]) - ROLE_ORDER.indexOf(a as (typeof ROLE_ORDER)[number])).map(roleWord).join(', ');

/** Active, Invited (with time left), Invite expired (with the exact time) or Disabled: always a colour, an icon and a word. */
export function StatusCell({ user }: { readonly user: UserItem }) {
  const [now] = useState(Date.now);
  const m = messages.status;
  if (user.status === 'disabled') return <Pill tone="unverified" icon="minus">{m.disabled}</Pill>;
  if (user.status === 'active') return <Pill tone="verified" icon="check">{m.active}</Pill>;
  const expires = timeMs(user.inviteExpiresAt ?? null);
  if (expires !== null && expires <= now) {
    return <><Pill tone="warning">{m.expired}</Pill> <span className="sm muted tbl-prose">{formatDateTime(expires)}</span></>;
  }
  return (
    <>
      <Pill tone="unverified" icon="clock">{m.invited}</Pill>
      {expires !== null && <> <span className="sm muted tbl-prose">{messages.expiresIn(formatDurationWords((expires - now) / 1000))}</span></>}
    </>
  );
}

export const UserName = ({ name }: { readonly name: string }) => <span className="mono"><UntrustedText text={name} /></span>;
export const createdText = (user: UserItem) => formatDate(user.createdAt);
