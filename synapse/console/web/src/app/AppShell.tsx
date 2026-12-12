import { Fragment, Suspense, lazy, useEffect, useRef, useState, type ReactNode } from 'react';
import type { NavEntry } from '@/api';
import { useCan, useMe } from '@/auth';
import { useHeartbeat, useLeaving, useServerPresence } from '@/features/desk/queries';
import { LiveBanner } from '@/live';
import { Icon, IconButton, Link, Segmented, Tooltip, cx, navIcon, useMediaQuery, useRouter, type IconName } from '@/ui';
import { messages } from './messages';
import { ProfileMenu } from './ProfileMenu';
import { useTheme } from './theme';
import { findRoute } from './RouteOutlet';
import './AppShell.css';

// Loaded only in fixture mode. The env check is spelled out so a normal build drops the chunk.
const FixtureTools = import.meta.env.VITE_FIXTURES === '1' ? lazy(() => import('./FixtureTools')) : null;

interface ShellSlots {
  readonly callBar?: ReactNode;
  readonly notifications?: ReactNode;
}

/** Under 768 px the density and theme controls move from the top bar into the profile menu, so the bar keeps one row. */
const phoneQuery = '(max-width: 47.99rem)';
const usePhone = () => useMediaQuery(phoneQuery);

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
  const current = me.nav.filter((entry) => path === entry.path || path.startsWith(`${entry.path}/`)).sort((a, b) => b.path.length - a.path.length)[0];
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
      if (event.key === 'Tab') {
        // Focus cycles through the menu button and the drawer links; the rest of the page is inert.
        const ring = [menuButton.current, ...(drawer.current?.querySelectorAll<HTMLElement>('a[href]') ?? [])].filter((el): el is HTMLElement => el !== null);
        const first = ring[0];
        const last = ring[ring.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
        return;
      }
      if (event.key !== 'Escape') return;
      setNavOpen(false);
      menuButton.current?.focus();
    };
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('keydown', onKey); };
  }, [navOpen]);
  // The page behind the drawer is inert while it is open; widening to 1024 px hides the drawer, so close it then.
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return undefined;
    const list = window.matchMedia('(min-width: 64rem)');
    const on = (event: MediaQueryListEvent) => { if (event.matches) setNavOpen(false); };
    list.addEventListener('change', on);
    return () => { list.removeEventListener('change', on); };
  }, []);
  const rail = findRoute(path)?.route.shell === 'rail';
  const crumb = current && path !== current.path ? findRoute(path)?.route.title ?? current.label : current?.label;

  return (
    <div className={cx('app', rail && 'is-rail')}>
      <a className="skip" href="#main" inert={navOpen}>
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
        <div className="brand" inert={navOpen}>
          <span className="mark">
            <Icon name="sliders" />
          </span>
          <span>Synapse</span>
        </div>
        <nav className="crumb sm" aria-label="Breadcrumb" inert={navOpen}>
          {current ? (
            <>
              {current.group} / <b>{crumb}</b>
            </>
          ) : (
            <b>Synapse console</b>
          )}
        </nav>
        <div className="top-end row g3" inert={navOpen}>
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
              <h2>{group}</h2>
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

      {callBar !== undefined && <div className="callbar" inert={navOpen}>{callBar}</div>}

      <main className="main" id="main" tabIndex={-1} inert={navOpen}>
        <div className="col g4">
          <LiveBanner />
          {children}
        </div>
      </main>
    </div>
  );
}

/** The notifications slot: a bell. Offers and consults will fill it in. */
export function NotificationsBell() {
  return <IconButton icon="bell" label="Notifications" tipSide="left" />;
}
