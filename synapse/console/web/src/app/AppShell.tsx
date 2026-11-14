import { Suspense, lazy, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, request, type NavEntry } from '@/api';
import { useMe } from '@/auth';
import { LiveBanner } from '@/live';
import { Avatar, Button, Icon, IconButton, Link, Segmented, iconNames, useRouter, useToast, type IconName } from '@/ui';
import { messages } from './messages';
import { clearSessionEnding, markSessionEnding } from './providers';
import { useTheme } from './theme';
import { findRoute } from './RouteOutlet';
import './AppShell.css';

// Loaded only in fixture mode. The env check is spelled out so a normal build drops the chunk.
const FixtureTools = import.meta.env.VITE_FIXTURES === '1' ? lazy(() => import('./FixtureTools')) : null;

/** Named regions of the shell. A screen or a later feature fills a slot without rewriting the shell. */
interface ShellSlots {
  /** Global call bar: call id, timer, mute, hold. Sits under the top bar on every route. */
  readonly callBar?: ReactNode;
  /** Bell and anything else that lives at the right of the top bar. */
  readonly notifications?: ReactNode;
}

function iconFor(name: string): IconName {
  return iconNames.find((known) => known === name) ?? 'layers';
}

/** Groups keep the order the server sent them in. */
function groupNav(entries: readonly NavEntry[]): readonly { group: string; items: NavEntry[] }[] {
  const groups: { group: string; items: NavEntry[] }[] = [];
  for (const entry of entries) {
    const existing = groups.find((candidate) => candidate.group === entry.group);
    if (existing) existing.items.push(entry);
    else groups.push({ group: entry.group, items: [entry] });
  }
  return groups;
}

/** Ends the session on the server, then drops every cached answer so the gate asks /api/me again and shows sign-in. */
function SignOut() {
  const queryClient = useQueryClient();
  const { push } = useToast();
  return (
    <Button
      size="sm"
      variant="quiet"
      onClick={() => {
        // Stop what is in flight and drop every other screen's data, so nothing refetches and answers 401
        // ("session ended"). Only /api/me is reset: the gate then shows the truth, even if logout failed.
        markSessionEnding();
        const me = apiQuery(endpoints.me).queryKey;
        void queryClient.cancelQueries()
          .then(() => request(endpoints.logout))
          .catch(() => {
            clearSessionEnding();
            // Fixed text only: never the server's message.
            push({ tone: 'danger', ...messages.signOutFailed });
          })
          .then(() => queryClient.cancelQueries())
          .then(() => {
            queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== me[0] });
            return queryClient.resetQueries({ queryKey: me });
          });
      }}
    >
      Sign out
    </Button>
  );
}

export function AppShell({ callBar, notifications, children }: ShellSlots & { readonly children: ReactNode }) {
  const me = useMe();
  const { path } = useRouter();
  const { resolved, setTheme, density, setDensity } = useTheme();
  const current = me.nav.find((entry) => path === entry.path || path.startsWith(`${entry.path}/`));
  // A screen below a nav entry names itself in the breadcrumb: Flows / Flow editor.
  const crumb = current && path !== current.path ? findRoute(path)?.route.title ?? current.label : current?.label;

  return (
    <div className="app">
      <a className="skip" href="#main">
        Skip to content
      </a>
      <header className="top">
        <div className="brand">
          <span className="mark">
            <Icon name="sliders" />
          </span>
          <span>Synapse</span>
        </div>
        <nav className="crumb sm" aria-label="Breadcrumb">
          {current ? (
            <>
              {current.group} / <b>{crumb}</b>
            </>
          ) : (
            <b>Synapse console</b>
          )}
        </nav>
        <div className="top-end row g3">
          {FixtureTools && (
            <Suspense fallback={null}>
              <FixtureTools />
            </Suspense>
          )}
          <Segmented
            label="Density"
            value={density}
            options={[
              { value: 'comfortable', label: 'Comfortable' },
              { value: 'compact', label: 'Compact' },
            ]}
            onChange={setDensity}
          />
          <IconButton
            icon={resolved === 'dark' ? 'sun' : 'moon'}
            label={resolved === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            onClick={() => {
              setTheme(resolved === 'dark' ? 'light' : 'dark');
            }}
          />
          {notifications}
          <SignOut />
          <Avatar kind="person" name={me.name} presence="online" />
        </div>
      </header>

      <aside className="side">
        <nav aria-label="Main">
          {groupNav(me.nav).map(({ group, items }) => (
            <div key={group} className="nav-group">
              <h4>{group}</h4>
              {items.map((entry) => (
                <Link key={entry.id} to={entry.path} className="nav">
                  <Icon name={iconFor(entry.icon)} />
                  <span>{entry.label}</span>
                </Link>
              ))}
            </div>
          ))}
        </nav>
      </aside>

      {callBar !== undefined && <div className="callbar">{callBar}</div>}

      <main className="main" id="main" tabIndex={-1}>
        <div className="col g3">
          <LiveBanner />
          {children}
        </div>
      </main>
    </div>
  );
}

/** The notifications slot: a bell. Offers and consults will fill it in (spec 4.1). */
export function NotificationsBell() {
  return <IconButton icon="bell" label="Notifications" />;
}
