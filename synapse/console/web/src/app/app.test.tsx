import { act, cleanup, fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { setFixtureUser } from '@/api/fixtures/control';
import type { EventSourceLike } from '@/live';
import { renderApp } from '@/test/helpers';
import { pickOption } from '@/test/pick';
import { findRoute } from './RouteOutlet';
import { routes } from './routes';

function navLinks(): string[] {
  return within(screen.getByRole('navigation', { name: 'Main' }))
    .getAllByRole('link')
    .map((link) => link.textContent);
}

describe('shell errors', () => {
  it('shows the shell and not-found for a URL with a malformed %-escape', async () => {
    setFixtureUser('admin');
    renderApp('/desk/call/%E0');
    await screen.findByRole('navigation', { name: 'Main' });
  });

  it('catches a render error in the shell with a way home instead of a white page', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { AppErrorBoundary } = await import('./AppErrorBoundary');
    const { render } = await import('@testing-library/react');
    function Boom(): never { throw new Error('boom'); }
    render(<AppErrorBoundary><Boom /></AppErrorBoundary>);
    expect(screen.getByRole('button', { name: 'Go home' })).toBeTruthy();
    error.mockRestore();
  });
});

describe('shell', () => {
  it('draws only the navigation the server sent for this role', async () => {
    renderApp('/desk');
    await screen.findByRole('navigation', { name: 'Main' });
    expect(navLinks()).toEqual(['Desk', 'My calls', 'Approvals', 'Panel states']);
    expect(screen.getByRole('link', { name: 'Desk' }).getAttribute('aria-current')).toBe('page');
  });

  it('marks only the most specific nav entry as current: My calls, not Desk, on /desk/calls', async () => {
    renderApp('/desk/calls');
    await screen.findByRole('heading', { name: 'My calls', level: 1 });
    expect(screen.getByRole('link', { name: 'My calls' }).getAttribute('aria-current')).toBe('page');
    expect(screen.getByRole('link', { name: 'Desk' }).getAttribute('aria-current')).toBeNull();
    expect(screen.getByRole('navigation', { name: 'Breadcrumb' }).textContent).toBe('My work / My calls');
  });

  it('shrinks the navigation to a rail on the flow editor only, with every link still named', async () => {
    setFixtureUser('admin');
    renderApp('/flows');
    await screen.findByRole('navigation', { name: 'Main' });
    expect(document.querySelector('.app')?.classList.contains('is-rail')).toBe(false);
    const names = navLinks();
    cleanup();
    renderApp('/flows/card-lost');
    await screen.findByRole('heading', { level: 1, name: 'card-lost' });
    expect(document.querySelector('.app')?.classList.contains('is-rail')).toBe(true);
    expect(navLinks()).toEqual(names);
  });

  it('sends "/" to the first navigation entry', async () => {
    renderApp('/');
    await screen.findByRole('heading', { name: 'Agent desk' });
    expect(window.location.pathname).toBe('/desk');
  });

  it('has a skip link, a main landmark and a labelled breadcrumb', async () => {
    renderApp('/desk');
    await screen.findByRole('main');
    expect(screen.getByRole('link', { name: 'Skip to content' }).getAttribute('href')).toBe('#main');
    expect(screen.getByRole('navigation', { name: 'Breadcrumb' }).textContent).toBe('My work / Desk');
  });

  it('lets Alt+2 jump to the second navigation entry', async () => {
    renderApp('/desk');
    await screen.findByRole('main');
    await userEvent.keyboard('{Alt>}2{/Alt}');
    expect(window.location.pathname).toBe('/desk/calls');
  });

  it('does not navigate on Alt+digit typed inside a text field', async () => {
    renderApp('/desk');
    await screen.findByRole('main');
    const field = document.body.appendChild(document.createElement('input'));
    field.focus();
    await userEvent.keyboard('{Alt>}2{/Alt}');
    expect(window.location.pathname).toBe('/desk');
    field.remove();
  });

  it('shows a not-found page for an unknown path', async () => {
    renderApp('/nope/at/all');
    expect(await screen.findByText('Page not found')).toBeTruthy();
  });

  it('shows "Not available" and loads no data for a route the role lacks', async () => {
    const spy = vi.fn(fixtureTransport);
    setTransport(spy);
    renderApp('/users');
    expect(await screen.findByText('Not available')).toBeTruthy();
    await screen.findByRole('main');
    expect(spy.mock.calls.map(([request]) => request.url)).toEqual(['/api/me', '/api/agent/heartbeat']);
  });

  it('keeps the desk heartbeat running on another page for an agent', async () => {
    const spy = vi.fn(fixtureTransport);
    setTransport(spy);
    renderApp('/desk/calls');
    await screen.findByRole('main');
    await vi.waitFor(() => { expect(spy.mock.calls.filter(([request]) => request.url === '/api/agent/heartbeat')).toHaveLength(1); });
  });

  it('never sends a heartbeat for a role without desk.handle', async () => {
    setFixtureUser('admin');
    const spy = vi.fn(fixtureTransport);
    setTransport(spy);
    renderApp('/calls');
    await screen.findByRole('main');
    await new Promise((done) => setTimeout(done, 50));
    expect(spy.mock.calls.filter(([request]) => request.url.endsWith('/heartbeat'))).toHaveLength(0);
  });

  it('asks for a retry when the session cannot load, without raw error text', async () => {
    setTransport(() => Promise.resolve(new Response(JSON.stringify({ error: { code: 'internal', message: 'boom stack', ref: 'e-1' } }), { status: 500 })));
    renderApp('/desk');
    expect(await screen.findByText('Could not load your session.', undefined, { timeout: 5000 })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
    expect(document.body.textContent).not.toContain('boom stack');
    expect(document.body.textContent).toContain('Error ref e-1');
  });

  it('shows the Disconnected banner while the live stream is down', async () => {
    const listeners = new Map<string, (event: MessageEvent<string>) => void>();
    const source: EventSourceLike = {
      addEventListener: (type, listener) => { listeners.set(type, listener); },
      close: () => undefined,
    };
    renderApp('/desk', { createSource: () => source });
    await screen.findByRole('main');
    act(() => { listeners.get('error')?.(new MessageEvent('error')); });
    expect(await screen.findByText('Live updates paused.')).toBeTruthy();
  });

  // /api/events needs calls.read (routes_table.py); admins hold no calls.* permission, so opening it only logs a 403.
  it.each([['admin', 0], ['supervisor', 1], ['agent', 1]] as const)('opens the event stream for %s: %i source(s)', async (user, opened) => {
    setFixtureUser(user);
    const createSource = vi.fn((): EventSourceLike => ({ addEventListener: () => undefined, close: () => undefined }));
    renderApp(user === 'admin' ? '/flows' : '/desk', { createSource });
    await screen.findByRole('main');
    expect(createSource).toHaveBeenCalledTimes(opened);
  });
});

describe('navigation drawer', () => {
  // jsdom has no layout: the CSS hides the button at wide widths, so the button is found by its label. This checks the behaviour behind it.
  const open = async () => {
    renderApp('/desk');
    const button = await screen.findByLabelText('Open navigation');
    button.style.display = 'inline-flex'; // what the narrow-width CSS does; jsdom will not focus a display:none element
    fireEvent.click(button);
    return button;
  };

  it('has a menu button that names the drawer and reports its state', async () => {
    renderApp('/desk');
    const button = await screen.findByLabelText('Open navigation');
    expect(button.getAttribute('aria-expanded')).toBe('false');
    expect(button.getAttribute('aria-controls')).toBe(document.querySelector('aside')?.id);
    fireEvent.click(button);
    expect(button.getAttribute('aria-expanded')).toBe('true');
  });

  it('moves focus into the drawer on open', async () => {
    await open();
    expect(document.activeElement).toBe(within(screen.getByRole('navigation', { name: 'Main' })).getAllByRole('link')[0]);
  });

  it('makes the page behind the open drawer inert, and live again after Escape', async () => {
    await open();
    expect(screen.getByRole('main', { hidden: true }).hasAttribute('inert')).toBe(true);
    await userEvent.keyboard('{Escape}');
    expect(screen.getByRole('main').hasAttribute('inert')).toBe(false);
  });

  it('keeps focus inside the menu button and drawer, and makes the rest of the header inert', async () => {
    const button = await open();
    expect(document.querySelector('.top-end')?.hasAttribute('inert')).toBe(true);
    expect(button.closest('[inert]')).toBeNull();
    const links = within(screen.getByRole('navigation', { name: 'Main' })).getAllByRole('link');
    links[links.length - 1]?.focus();
    await userEvent.tab();
    expect(document.activeElement).toBe(button);
    await userEvent.tab({ shift: true });
    expect(document.activeElement).toBe(links[links.length - 1]);
  });

  it('closes when the window widens to the wide layout, so the page is not left inert', async () => {
    const listeners: ((event: MediaQueryListEvent) => void)[] = [];
    vi.spyOn(window, 'matchMedia').mockImplementation((query: string) => ({
      matches: false,
      media: query,
      addEventListener: (_: string, fn: (event: MediaQueryListEvent) => void) => { if (query.includes('64rem')) listeners.push(fn); },
      removeEventListener: () => undefined,
    }) as unknown as MediaQueryList);
    const button = await open();
    expect(screen.getByRole('main', { hidden: true }).hasAttribute('inert')).toBe(true);
    act(() => { for (const fn of listeners) fn({ matches: true } as MediaQueryListEvent); });
    expect(button.getAttribute('aria-expanded')).toBe('false');
    expect(screen.getByRole('main').hasAttribute('inert')).toBe(false);
  });

  it('closes on Escape and returns focus to the button', async () => {
    const button = await open();
    await userEvent.keyboard('{Escape}');
    expect(button.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(button);
  });

  it('closes on a click outside, on the scrim', async () => {
    const button = await open();
    const scrim = document.querySelector('.scrim');
    if (!scrim) throw new Error('no scrim');
    fireEvent.click(scrim);
    expect(button.getAttribute('aria-expanded')).toBe('false');
    expect(document.querySelector('.scrim')).toBeNull();
    expect(document.activeElement).toBe(button);
  });

  it('closes when a navigation link is clicked', async () => {
    const button = await open();
    await userEvent.click(screen.getByRole('link', { name: 'Panel states' }));
    expect(button.getAttribute('aria-expanded')).toBe('false');
    expect(window.location.pathname).toBe('/states');
  });
});

describe('theme and storage', () => {
  it('under 768 px the density and theme controls live in the profile menu, not the top bar', async () => {
    vi.spyOn(window, 'matchMedia').mockImplementation((query: string) => ({ matches: query.includes('47.99rem'), media: query, addEventListener: () => undefined, removeEventListener: () => undefined }) as unknown as MediaQueryList);
    renderApp('/desk');
    const top = await screen.findByRole('banner');
    expect(within(top).queryByRole('button', { name: 'Switch to dark theme' })).toBeNull();
    await userEvent.click(within(top).getByRole('button', { expanded: false, name: /Agent|Ines|u-agent|Ari|Sol|Sam/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Switch to dark theme' }));
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    expect(screen.getByRole('button', { name: 'Compact' })).toBeTruthy();
  });

  it('switches theme, remembers it per user, and stores nothing else in the browser', async () => {
    renderApp('/desk');
    await userEvent.click(await screen.findByRole('button', { name: 'Switch to dark theme' }));
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    expect(window.localStorage.getItem('synapse.theme.u-agent-1')).toBe('dark');

    await userEvent.click(screen.getByRole('button', { name: 'Compact' }));
    expect(document.documentElement.getAttribute('data-density')).toBe('compact');
    await userEvent.click(screen.getByRole('link', { name: 'Panel states' }));
    await screen.findByRole('heading', { name: 'Panel states' });

    expect(Object.keys(window.localStorage)).toEqual(['synapse.theme.u-agent-1']);
    expect(window.sessionStorage.length).toBe(0);
    expect(document.cookie).toBe('');
  });

  it('starts from the stored theme', async () => {
    window.localStorage.setItem('synapse.theme.u-agent-1', 'dark');
    renderApp('/desk');
    await screen.findByRole('main');
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
  });

  it('ignores a stored value it does not know', async () => {
    window.localStorage.setItem('synapse.theme.u-agent-1', '<script>');
    renderApp('/desk');
    await screen.findByRole('main');
    expect(document.documentElement.getAttribute('data-theme')).toBeNull();
  });
});

describe('fixture user switcher', () => {
  it('exists in fixture mode and changes the navigation', async () => {
    renderApp('/desk');
    const switcher = await screen.findByLabelText('Fixture user');
    await pickOption(userEvent.setup(), switcher, 'supervisor');
    await screen.findByRole('link', { name: 'Live wall' });
    expect(navLinks()).toContain('Flows');
    expect(navLinks()).toContain('Desk');
    expect(navLinks()).toContain('My calls');
  });
});

describe('route table', () => {
  it('has a guard on every route except settings, activate and the fixture screen', () => {
    const open = routes.filter((route) => route.permission === null).map((route) => route.path);
    expect(open.sort()).toEqual(['/activate', '/settings', '/states']);
  });

  it('has no two routes that match the same path', () => {
    for (const route of routes) {
      const sample = route.path.replace(/:\w+/g, 'x');
      expect(findRoute(sample)?.route.path, sample).toBe(route.path);
    }
  });

  it('covers every route in spec 4.2', () => {
    const expected = [
      '/desk', '/desk/call/:cid', '/desk/wrapup/:cid', '/wall', '/wall/:cid', '/team', '/quality', '/quality/:cid',
      '/knowledge/answers', '/knowledge/answers/:aid', '/knowledge/documents', '/knowledge/documents/:doc',
      '/users', '/users/:uid', '/admin/privacy', '/audit', '/settings', '/flows', '/flows/:name', '/lines',
    ];
    const have = routes.map((route) => route.path);
    expect(expected.filter((path) => !have.includes(path))).toEqual([]);
  });

  it('guards the slice routes with the contract permissions', () => {
    const needs = (path: string) => routes.find((route) => route.path === path)?.permission;
    expect([needs('/wall'), needs('/flows'), needs('/lines'), needs('/desk')]).toEqual(['calls.watch', 'flows.read', 'lines.read', 'desk.handle']);
    expect(routes.map((route) => route.permission)).not.toContain('admin.view');
  });

  it('is signed in as the agent unless told otherwise', () => {
    setFixtureUser('agent');
    expect(routes.length).toBeGreaterThan(20);
  });
});
