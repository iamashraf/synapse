import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser, type FixtureUserKey } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { idleSource, renderApp, testQueryClient } from '@/test/helpers';
import { App } from './App';
import navByRoles from '@/api/nav-by-roles.json';
import { fixtureOnlyNav, fixtureUsers } from '@/api/fixtures/data';

const links = () => within(screen.getByRole('navigation', { name: 'Main' })).getAllByRole('link').map((l) => l.textContent);
const headings = () => within(screen.getByRole('navigation', { name: 'Main' })).getAllByRole('heading').map((h) => h.textContent);
async function openAs(user: FixtureUserKey, path: string) {
  setFixtureUser(user);
  renderApp(path);
  await screen.findByRole('navigation', { name: 'Main' });
}

describe('landing', () => {
  it.each([
    ['admin', '/overview'],
    ['supervisor', '/wall'],
    ['agent', '/desk'],
    ['admin+supervisor', '/wall'],
    ['agent+supervisor', '/wall'],
  ] as const)('%s lands on %s', async (user, path) => {
    await openAs(user, '/');
    await vi.waitFor(() => { expect(window.location.pathname).toBe(path); });
  });
});

describe('role-based nav', () => {
  it('orders sections My work, Monitor, Set up, People, then the rest', async () => {
    await openAs('agent+supervisor', '/desk');
    expect(headings()).toEqual(['My work', 'Monitor', 'Set up', 'People', 'Tools']);
  });

  it('shows Users once in the union nav', async () => {
    await openAs('admin+supervisor', '/overview');
    expect(links().filter((label) => label === 'Users')).toHaveLength(1);
  });

  it('gives an admin no calls view in the nav', async () => {
    await openAs('admin', '/overview');
    expect(links()).not.toContain('Live wall');
    expect(links()).not.toContain('Desk');
  });
});

describe('each role sees exactly its nav items', () => {
  const tail = fixtureOnlyNav.map((entry) => entry.label);
  const server = navByRoles as Record<string, { nav: { label: string }[] }>;
  it.each(['agent', 'supervisor', 'admin', 'admin+supervisor', 'agent+supervisor', 'superuser'] as const)('%s', async (user) => {
    await openAs(user, '/states');
    expect([...links()].sort()).toEqual([...(server[user]?.nav ?? []).map((entry) => entry.label), ...tail].sort());
  });
  // Hard-coded rows, so the test does not only compare nav-by-roles.json with itself.
  it.each([
    ['agent', 'Desk', 'Live wall'],
    ['supervisor', 'Team', 'Caller simulator'],
    ['supervisor', 'Settings', 'Privacy'],
    ['admin', 'Settings', 'Live wall'],
    ['superuser', 'Privacy', 'Desk'],
  ] as const)('spot check: %s sees %s and not %s', async (user, has, hasNot) => {
    await openAs(user, '/states');
    expect(links()).toContain(has);
    expect(links()).not.toContain(hasNot);
  });
});

describe('route guard follows the nav', () => {
  it('keeps an admin out of the wall by URL and mounts no wall screen', async () => {
    const spy = vi.fn(fixtureTransport);
    setTransport(spy);
    await openAs('admin', '/wall');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(screen.getByText(/needs a supervisor/)).toBeTruthy();
    expect(spy.mock.calls.map(([request]) => request.url)).not.toContain('/api/calls');
  });

  it('keeps an admin out of the call detail route by URL', async () => {
    await openAs('admin', '/wall/a210');
    expect(await screen.findByText('Not available')).toBeTruthy();
  });

  it('keeps an agent out of /flows', async () => {
    await openAs('agent', '/flows');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(screen.getByText(/needs a supervisor, a flow designer, an administrator or a superuser/)).toBeTruthy();
  });

  it('uses the not-your-views sentence when only the nav check fails', async () => {
    // every fixture role's held pages are in its nav (a supervisor's desk too): a /api/me without the Desk entry
    setTransport(async (r) => {
      const res = await fixtureTransport(r);
      if (!r.url.endsWith('/api/me')) return res;
      const me = await res.json() as { nav: { id: string }[] };
      return new Response(JSON.stringify({ ...me, nav: me.nav.filter((e) => e.id !== 'desk' && e.id !== 'mycalls') }), { status: res.status, headers: res.headers });
    });
    await openAs('supervisor', '/desk/calls');
    expect(await screen.findByText("This page is not part of your role's views.")).toBeTruthy();
  });

  it('does not tell a signed-in user that /activate is outside their role', async () => {
    await openAs('agent', '/activate');
    await screen.findByRole('main');
    expect(screen.queryByText("This page is not part of your role's views.")).toBeNull();
  });

  it('opens a typed URL that is inside the nav, and the /lines alias', async () => {
    await openAs('supervisor', '/queue');
    expect(await screen.findByRole('heading', { level: 1, name: 'Queue and agents' })).toBeTruthy();
  });

  it('opens the /lines alias for someone with Phone numbers', async () => {
    await openAs('admin', '/lines');
    expect(await screen.findByRole('heading', { level: 1, name: 'Phone numbers' })).toBeTruthy();
  });
});

const profileButton = () => screen.getByRole('button', { name: /, online/ });
const openMenu = () => userEvent.click(profileButton());

describe('who you are', () => {
  it('shows role names in the profile menu, with a Your roles section only for several roles', async () => {
    await openAs('admin', '/overview');
    expect(screen.queryByText('Admin')).toBeNull();
    await openMenu();
    expect(screen.getByText('Admin')).toBeTruthy();
    expect(screen.queryByRole('region', { name: 'Your roles' })).toBeNull();
  });

  it('lists what each role adds when there are several', async () => {
    await openAs('admin+supervisor', '/overview');
    await openMenu();
    expect(screen.getByText('Admin, Supervisor')).toBeTruthy();
    const panel = screen.getByRole('region', { name: 'Your roles' });
    expect(panel.textContent).toContain('Monitor live calls');
    expect(panel.textContent).toContain('Set up flows');
  });

  it('closes on Escape with focus back on the button, and on an outside click', async () => {
    await openAs('admin', '/overview');
    await openMenu();
    const button = profileButton();
    expect(button.getAttribute('aria-expanded')).toBe('true');
    expect(document.getElementById(button.getAttribute('aria-controls') ?? '')).toBeTruthy();
    await userEvent.keyboard('{Escape}');
    expect(button.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(button);
    await userEvent.click(button);
    await userEvent.click(document.body);
    expect(button.getAttribute('aria-expanded')).toBe('false');
  });
});

const unauth = () => Promise.resolve(new Response(JSON.stringify({ error: { code: 'unauthenticated', message: 'x', ref: 'e-1' } }), { status: 401 }));

async function signInAt(user: FixtureUserKey, asked: string) {
  let signedIn = false;
  setTransport((request) => {
    if (request.url === '/api/login') { signedIn = true; return Promise.resolve(new Response(null, { status: 204 })); }
    if (request.url === '/api/me' && !signedIn) return unauth();
    return fixtureTransport(request);
  });
  setFixtureUser(user);
  renderApp(asked);
  await userEvent.type(await screen.findByLabelText('Username'), 'ari');
  await userEvent.type(screen.getByLabelText('Password'), 'pw{Enter}');
  await screen.findByRole('navigation', { name: 'Main' });
}

describe('signed out', () => {
  function signedOut(): string[] {
    const seen: string[] = [];
    setTransport((request) => {
      seen.push(`${request.method} ${new URL(request.url, 'http://x').pathname}`);
      return request.url === '/api/activate' ? Promise.resolve(new Response(null, { status: 204 })) : unauth();
    });
    return seen;
  }

  it('/activate shows the activation form, not sign-in, and no shell (mutant: SessionGate sends it to sign-in)', async () => {
    const seen = signedOut();
    renderApp('/activate');
    await screen.findByRole('heading', { name: 'Activate your account' });
    expect(screen.queryByRole('heading', { name: 'Sign in to Synapse console' })).toBeNull();
    expect(screen.queryByRole('navigation', { name: 'Main' })).toBeNull();
    expect(seen).toEqual(['GET /api/me']);
  });

  it.each(['/users', '/activate/x', '/settings', '/'])('%s still shows only the sign-in form', async (path) => {
    signedOut();
    renderApp(path);
    await screen.findByRole('heading', { name: 'Sign in to Synapse console' });
    expect(screen.queryByRole('heading', { name: 'Activate your account' })).toBeNull();
  });
});

describe('must change password', () => {
  it('shows the set-password card instead of the shell while /api/me says so', async () => {
    setTransport((request) => {
      if (request.url === '/api/me') {
        return fixtureTransport(request).then(async (reply) => Response.json({ ...(await reply.json() as object), must_change_password: true }));
      }
      return fixtureTransport(request);
    });
    setFixtureUser('supervisor');
    window.history.replaceState(null, '', '/wall');
    render(<App queryClient={testQueryClient()} createSource={() => idleSource} />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Set your password' })).toBeTruthy();
    expect(screen.queryByRole('navigation', { name: 'Main' })).toBeNull();
  });
});

describe('sign-in and sign-out', () => {
  it('after sign-in keeps the intended page when it is inside the nav', async () => {
    await signInAt('supervisor', '/queue');
    expect(window.location.pathname).toBe('/queue');
  });

  it('after sign-in goes home when the intended page is outside the nav', async () => {
    await signInAt('admin', '/wall');
    await vi.waitFor(() => { expect(window.location.pathname).toBe('/overview'); });
  });

  it('sign-out leaves no role-specific data cached (only the session and health stay)', async () => {
    let signedOut = false;
    setTransport((request) => {
      if (request.url === '/api/logout') { signedOut = true; return Promise.resolve(new Response(null, { status: 204 })); }
      if (request.url === '/api/me' && signedOut) return unauth();
      return fixtureTransport(request);
    });
    setFixtureUser('supervisor');
    const client = testQueryClient();
    window.history.replaceState(null, '', '/wall');
    render(<App queryClient={client} createSource={() => idleSource} />);
    await screen.findByRole('region', { name: 'Live calls' });
    expect(client.getQueryCache().getAll().length).toBeGreaterThan(1);
    await openMenu();
    await userEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    await screen.findByRole('heading', { name: 'Sign in to Synapse console' });
    const keys = client.getQueryCache().getAll().map((query) => JSON.stringify(query.queryKey));
    expect(keys.filter((key) => !/^\["(me|health)"/.test(key))).toEqual([]);
  });

  it('Switch account ends the session the same way and lands on sign-in with the username focused', async () => {
    let signedOut = false;
    setTransport((request) => {
      if (request.url === '/api/logout') { signedOut = true; return Promise.resolve(new Response(null, { status: 204 })); }
      if (request.url === '/api/me' && signedOut) return unauth();
      return fixtureTransport(request);
    });
    setFixtureUser('supervisor');
    const client = testQueryClient();
    window.history.replaceState(null, '', '/wall');
    render(<App queryClient={client} createSource={() => idleSource} />);
    await screen.findByRole('region', { name: 'Live calls' });
    await openMenu();
    await userEvent.click(screen.getByRole('button', { name: 'Switch account' }));
    await screen.findByRole('heading', { name: 'Sign in to Synapse console' });
    expect(signedOut).toBe(true);
    expect(screen.queryByText(/session ended/i)).toBeNull();
    expect(document.activeElement).toBe(screen.getByLabelText('Username'));
    expect((screen.getByLabelText('Username') as HTMLInputElement).value).toBe(fixtureUsers.supervisor.name);
    const keys = client.getQueryCache().getAll().map((query) => JSON.stringify(query.queryKey));
    expect(keys.filter((key) => !/^\["(me|health)"/.test(key))).toEqual([]);
  });
});
