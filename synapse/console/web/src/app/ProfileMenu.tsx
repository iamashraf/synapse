import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, request } from '@/api';
import { useMe } from '@/auth';
import { Avatar, Button } from '@/ui';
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
 * The person's name opens a small menu: their roles, then "Switch account" and "Sign out". Both end the
 * session; neither is a shortcut around signing in. Escape or a click outside closes it and returns focus.
 */
export function ProfileMenu({ prefs }: { readonly prefs?: ReactNode }) {
  const me = useMe();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      setOpen(false);
      trigger.current?.focus();
    };
    const onPointer = (event: MouseEvent) => {
      if (event.target instanceof Node && !root.current?.contains(event.target)) setOpen(false);
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onPointer);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onPointer);
    };
  }, [open]);

  return (
    <div ref={root} className="profile">
      <button
        ref={trigger}
        type="button"
        className="btn quiet sm profile-btn"
        aria-expanded={open}
        aria-controls="profile-menu"
        onClick={() => { setOpen((was) => !was); }}
      >
        <Avatar kind="person" name={me.name} presence="online" />
        <span>{me.name}</span>
      </button>
      {open && (
        <div id="profile-menu" className="profile-panel col g2">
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
      )}
    </div>
  );
}
