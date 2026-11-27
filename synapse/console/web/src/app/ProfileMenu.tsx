import type { ReactNode } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, request } from '@/api';
import { useMe } from '@/auth';
import { Avatar, Button, Popover } from '@/ui';
import { messages } from './messages';
import { clearSessionEnding, markSessionEnding } from './providers';
import './ProfileMenu.css';

/** Ends the session on the server, then drops every cached answer so the gate asks /api/me again and shows sign-in. */
function endSession(queryClient: QueryClient) {
  // Stop what is in flight and drop every other screen's data, so nothing refetches and answers 401
  // ("session ended"). Only /api/me is reset: the gate then shows the truth, even if logout failed.
  markSessionEnding();
  const me = apiQuery(endpoints.me).queryKey;
  void queryClient.cancelQueries()
    .then(() => request(endpoints.logout))
    .catch(clearSessionEnding)
    .then(() => queryClient.cancelQueries())
    .then(() => {
      queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== me[0] });
      return queryClient.resetQueries({ queryKey: me });
    });
}

/**
 * The person's name opens a popover (ui/Popover): their roles, then "Switch account" and "Sign out". Both end the
 * session; neither is a shortcut around signing in. Escape or a click outside closes it and returns focus.
 */
export function ProfileMenu({ prefs }: { readonly prefs?: ReactNode }) {
  const me = useMe();
  const queryClient = useQueryClient();
  return (
    <Popover
      label={me.name}
      trigger={
        <button type="button" className="btn quiet sm profile-btn">
          <Avatar kind="person" name={me.name} presence="online" />
          <span>{me.name}</span>
        </button>
      }
    >
      <div className="col g2 profile-panel">
        <b className="sm">{me.name}</b>
        <span className="xs muted">{me.roles.map((role) => messages.roleLabels[role]).join(', ')}</span>
        {me.roles.length > 1 && (
          <section aria-label={messages.yourRoles}>
            <h3>{messages.yourRoles}</h3>
            <ul>
              {me.roles.map((role) => (
                <li key={role}>
                  <b>{messages.roleLabels[role]}</b> {messages.roleAdds[role]}
                </li>
              ))}
            </ul>
            <p className="xs muted">{messages.yourRolesNote}</p>
          </section>
        )}
        {prefs !== undefined && <div className="row g2 profile-prefs">{prefs}</div>}
        <div className="row g2">
          <Button size="sm" variant="quiet" onClick={() => { endSession(queryClient); }}>{messages.switchAccount}</Button>
          <Button size="sm" variant="quiet" onClick={() => { endSession(queryClient); }}>{messages.signOut}</Button>
        </div>
      </div>
    </Popover>
  );
}
