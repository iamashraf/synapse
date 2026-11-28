import { Fragment, Suspense, lazy, useEffect, useRef, useState, type ReactNode } from 'react';
import type { NavEntry } from '@/api';
import { useCan, useMe } from '@/auth';
import { useHeartbeat, useLeaving, useServerPresence } from '@/features/desk/queries';
import { LiveBanner } from '@/live';
import { Icon, IconButton, Link, Segmented, Tooltip, cx, navIcon, useRouter, type IconName } from '@/ui';
import { messages } from './messages';
import { ProfileMenu } from './ProfileMenu';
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

/** Under 768 px the density and theme controls move from the top bar into the profile menu, so the bar keeps one row. */
const phoneQuery = '(max-width: 767.98px)';
function usePhone(): boolean {
  const [phone, setPhone] = useState(() => typeof window.matchMedia === 'function' && window.matchMedia(phoneQuery).matches);
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const list = window.matchMedia(phoneQuery);
    const on = () => { setPhone(list.matches); };
    list.addEventListener('change', on);
    return () => { list.removeEventListener('change', on); };
  }, []);
  return phone;
}

function iconFor(name: string): IconName {
  return navIcon(name) ?? 'layers';
}

/** The four sections come first in the mockup's order; any other group follows in the order the server sent. */
function groupNav(entries: readonly NavEntry[]): readonly { group: string; items: NavEntry[] }[] {
  const groups: { group: string; items: NavEntry[] }[] = [];
  for (const entry of entries) {
    const existing = groups.find((candidate) => candidate.group === entry.group);
    if (existing) existing.items.push(entry);
    else groups.push({ group: entry.group, items: [entry] });
  }
  const rank = (group: string) => {
    const index = messages.navSections.findIndex((section) => section === group);
    return index < 0 ? messages.navSections.length : index;
  };
  return groups.map((group, order) => ({ group, order })).sort((a, b) => rank(a.group.group) - rank(b.group.group) || a.order - b.order).map(({ group }) => group);
}

export function AppShell({ callBar, notifications, children }: ShellSlots & { readonly children: ReactNode }) {
  const me = useMe();
  const desk = useCan()('desk.handle');
  useHeartbeat(desk);
  const held = useServerPresence()?.presence;
  // from any console page: a close or reload tells call-state, unless the server holds the agent offline
  useLeaving(desk && held !== undefined && held !== null && held !== 'offline');
  const { path } = useRouter();
  const { resolved, setTheme, density, setDensity } = useTheme();
  const phone = usePhone();
  const prefs = (
    <>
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
    </>
  );
  // the longest match: /desk/calls is My calls, not Desk below it
  const current = me.nav.filter((entry) => path === entry.path || path.startsWith(`${entry.path}/`)).sort((a, b) => b.path.length - a.path.length)[0];
  // A screen below a nav entry names itself in the breadcrumb: Flows / Flow editor.
  // Below 1024 px the sidebar is a drawer; CSS decides when. At wide widths this state is never set.
  const [navOpen, setNavOpen] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const drawer = useRef<HTMLElement>(null);
  const closeNav = () => {
    if (!navOpen) return;
    setNavOpen(false);
    menuButton.current?.focus();
  };
  useEffect(() => {
    if (!navOpen) return undefined;
    drawer.current?.querySelector<HTMLElement>('a')?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      setNavOpen(false);
      menuButton.current?.focus();
    };
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('keydown', onKey); };
  }, [navOpen]);
  const rail = findRoute(path)?.route.shell === 'rail';
  const crumb = current && path !== current.path ? findRoute(path)?.route.title ?? current.label : current?.label;

  return (
    <div className={cx('app', rail && 'is-rail')}>
      <a className="skip" href="#main">
        Skip to content
      </a>
      <header className="top">
        <button
          ref={menuButton}
          type="button"
          className="btn icon quiet menu-btn"
          aria-label="Open navigation"
          aria-expanded={navOpen}
          aria-controls="app-nav"
          onClick={() => { setNavOpen((open) => !open); }}
        >
          <Icon name="list" />
        </button>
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
          {!phone && prefs}
          {notifications}
          <ProfileMenu {...(phone ? { prefs } : {})} />
        </div>
      </header>

      {navOpen && <div className="scrim" aria-hidden="true" onClick={closeNav} />}
      <aside ref={drawer} id="app-nav" className={navOpen ? 'side is-open' : 'side'}>
        <nav aria-label="Main">
          {groupNav(me.nav).map(({ group, items }) => (
            <div key={group} className="nav-group">
              <h4>{group}</h4>
              {items.map((entry) => {
                const link = (
                  <Link to={entry.path} className="nav" onClick={closeNav} current={entry === current}>
                    <Icon name={iconFor(entry.icon)} />
                    <span>{entry.label}</span>
                  </Link>
                );
                return rail ? <Tooltip key={entry.id} text={entry.label} side="right" className="tip-rail">{link}</Tooltip> : <Fragment key={entry.id}>{link}</Fragment>;
              })}
            </div>
          ))}
        </nav>
      </aside>

      {callBar !== undefined && <div className="callbar">{callBar}</div>}

      <main className="main" id="main" tabIndex={-1}>
        <div className="col g4">
          <LiveBanner />
          {children}
        </div>
      </main>
    </div>
  );
}

/** The notifications slot: a bell. Offers and consults will fill it in (spec 4.1). */
export function NotificationsBell() {
  return <IconButton icon="bell" label="Notifications" tipSide="left" />;
}
