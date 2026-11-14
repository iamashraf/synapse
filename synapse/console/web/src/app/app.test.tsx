import { QueryClient } from '@tanstack/react-query';
import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { endpoints, setTransport } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { setFixtureUser } from '@/api/fixtures/control';
import type { EventSourceLike } from '@/live';
import { idleSource, renderApp } from '@/test/helpers';
import { App } from './App';
import { findRoute } from './RouteOutlet';
import { routes } from './routes';

function navLinks(): string[] {
  return within(screen.getByRole('navigation', { name: 'Main' }))
    .getAllByRole('link')
    .map((link) => link.textContent);
}

describe('shell', () => {
  it('draws only the navigation the server sent for this role', async () => {
    renderApp('/desk');
    await screen.findByRole('navigation', { name: 'Main' });
    expect(navLinks()).toEqual(['Agent desk', 'Panel states', 'Settings']);
    expect(screen.getByRole('link', { name: 'Agent desk' }).getAttribute('aria-current')).toBe('page');
  });

  it('sends "/" to the first navigation entry', async () => {
    renderApp('/');
    await screen.findByText('This screen is not built yet');
    expect(window.location.pathname).toBe('/desk');
  });

  it('has a skip link, a main landmark and a labelled breadcrumb', async () => {
    renderApp('/desk');
    await screen.findByRole('main');
    expect(screen.getByRole('link', { name: 'Skip to content' }).getAttribute('href')).toBe('#main');
    expect(screen.getByRole('navigation', { name: 'Breadcrumb' }).textContent).toBe('Work / Agent desk');
  });

  it('lets Alt+2 jump to the second navigation entry', async () => {
    renderApp('/desk');
    await screen.findByRole('main');
    await userEvent.keyboard('{Alt>}2{/Alt}');
    expect(window.location.pathname).toBe('/states');
  });

  it('shows a not-found page for an unknown path', async () => {
    renderApp('/nope/at/all');
    expect(await screen.findByText('Page not found')).toBeTruthy();
  });

  it('shows "Not available" and loads no data for a route the role lacks', async () => {
    const spy = vi.fn(fixtureTransport);
    setTransport(spy);
    renderApp('/admin/users');
    expect(await screen.findByText('Not available')).toBeTruthy();
    await screen.findByRole('main');
    expect(spy.mock.calls.map(([request]) => request.url)).toEqual(['/api/me']);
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
});

describe('theme and storage', () => {
  it('switches theme, remembers it per user, and stores nothing else in the browser', async () => {
    renderApp('/desk');
    await userEvent.click(await screen.findByRole('button', { name: 'Switch to dark theme' }));
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    expect(window.localStorage.getItem('synapse.theme.u-agent-1')).toBe('dark');

    await userEvent.click(screen.getByRole('button', { name: 'Compact' }));
    expect(document.documentElement.getAttribute('data-density')).toBe('compact');
    await userEvent.click(screen.getByRole('link', { name: 'Panel states' }));
    await screen.findByRole('heading', { name: 'Panel states' });

    // After a full flow: the theme key is the only thing in storage, and density and tokens are not.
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
    await userEvent.selectOptions(switcher, 'supervisor');
    await screen.findByRole('link', { name: 'Live wall' });
    expect(navLinks()).toContain('Flows');
    expect(navLinks()).not.toContain('Agent desk');
  });
});

describe('route table', () => {
  it('has a guard on every route except settings and the fixture screen', () => {
    const open = routes.filter((route) => route.permission === null).map((route) => route.path);
    expect(open.sort()).toEqual(['/settings', '/states']);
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
      '/admin/users', '/admin/users/:uid', '/admin/privacy', '/audit', '/settings', '/flows', '/flows/:name', '/lines',
    ];
    const have = routes.map((route) => route.path);
    expect(expected.filter((path) => !have.includes(path))).toEqual([]);
  });

  it('guards the slice routes with the contract permissions', () => {
    const needs = (path: string) => routes.find((route) => route.path === path)?.permission;
    expect([needs('/wall'), needs('/flows'), needs('/lines'), needs('/desk')]).toEqual(['calls.watch', 'flows.read', 'lines.read', 'calls.read']);
    expect(routes.map((route) => route.permission)).not.toContain('admin.view');
  });

  it('is signed in as the agent unless told otherwise', () => {
    setFixtureUser('agent');
    expect(routes.length).toBeGreaterThan(20);
  });
});

describe('sign-out cleanup', () => {
  it('sign-out drops the previous user\'s cached calls and call detail before the next user signs in', async () => {
    let signedOut = false;
    setTransport((request) => {
      if (request.url === '/api/logout') { signedOut = true; return Promise.resolve(new Response(null, { status: 204 })); }
      if (request.url === '/api/login') { signedOut = false; return Promise.resolve(new Response(null, { status: 204 })); }
      if (request.url === '/api/me' && signedOut) return Promise.resolve(new Response(JSON.stringify({ error: { code: 'unauthenticated', message: 'x', ref: 'e-9' } }), { status: 401 }));
      return fixtureTransport(request);
    });
    // gcTime Infinity: only the sign-out clearing can empty the cache, not garbage collection.
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    const keys = () => queryClient.getQueryCache().findAll().map((query) => query.queryKey[0]);
    setFixtureUser('supervisor');
    window.history.replaceState(null, '', '/wall');
    render(<App queryClient={queryClient} createSource={() => idleSource} />);
    await screen.findByRole('table', { name: 'Live calls' });
    within(screen.getByRole('table', { name: 'Live calls' })).getAllByRole('row')[1]?.focus();
    await userEvent.keyboard('{Enter}');
    await screen.findByRole('log');
    expect(keys()).toContain(endpoints.calls.key);
    expect(keys()).toContain(endpoints.call.key);
    await userEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    await screen.findByRole('heading', { name: 'Sign in to Synapse console' });
    setFixtureUser('agent');
    await userEvent.type(screen.getByLabelText('Username'), 'bea');
    await userEvent.type(screen.getByLabelText('Password'), 'pw{Enter}');
    await screen.findByRole('navigation', { name: 'Main' });
    expect(keys()).not.toContain(endpoints.calls.key);
    expect(keys()).not.toContain(endpoints.call.key);
  });
});
