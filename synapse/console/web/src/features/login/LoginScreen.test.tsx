import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { endpoints, request as apiRequest, setTransport, type Transport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { readRecentUsernames, rememberUsername } from '@/auth';
import { renderApp, renderWithProviders } from '@/test/helpers';
import LoginScreen from './LoginScreen';
import { messages } from './messages';
import { loginTestIds } from './testIds';

/** Sign out lives in the profile menu: open it first (the button's name ends with ", online"). */
const signOut = async () => {
  await userEvent.click(await screen.findByRole('button', { name: /, online/ }));
  await userEvent.click(screen.getByRole('button', { name: 'Sign out' }));
};

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const fail = (status: number, code: string) => json(status, { error: { code, message: 'internal words', ref: 'e-9' } });

/** Answers /api/login with `reply`, everything else from the fixtures. */
function loginReplies(reply: () => Promise<Response> | Response) {
  const logins: string[] = [];
  const transport: Transport = (request) => {
    if (request.url !== '/api/login') return fixtureTransport(request);
    logins.push(request.body ?? '');
    return Promise.resolve(reply());
  };
  setTransport(transport);
  return logins;
}

async function fill(username: string, password: string) {
  await userEvent.type(screen.getByLabelText('Username'), username);
  await userEvent.type(screen.getByLabelText('Password'), password);
}
const submit = () => userEvent.click(screen.getByRole('button', { name: 'Sign in' }));

describe('login screen', () => {
  it('renders a skip link, a main landmark, the h1 and one primary button', () => {
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    expect(screen.getByRole('heading', { level: 1, name: 'Sign in to Synapse console' })).toBeTruthy();
    expect(screen.getByRole('main')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Skip to content' }).getAttribute('href')).toBe('#main');
    expect(screen.getAllByRole('button')).toHaveLength(1);
    const password = screen.getByLabelText('Password');
    expect(password.getAttribute('type')).toBe('password');
    expect(password.getAttribute('autocomplete')).toBe('current-password');
    expect(screen.getByLabelText('Username').getAttribute('autocomplete')).toBe('username');
  });

  it('has no role picker', () => {
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    expect(screen.queryByText('Fixture user')).toBeNull();
    // the username input is a combobox only because of its recent-names list
    expect(document.querySelector('select')).toBeNull();
  });

  it('focuses the first field', () => {
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    expect(document.activeElement).toBe(screen.getByLabelText('Username'));
  });

  it('says a field is required when it is left on blur, and not before', async () => {
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    expect(screen.queryByText(messages.usernameRequired)).toBeNull();
    await userEvent.tab();
    expect(screen.getByText(messages.usernameRequired)).toBeTruthy();
    expect(screen.getByLabelText('Username').getAttribute('aria-invalid')).toBe('true');
    await userEvent.tab();
    await userEvent.tab();
    expect(screen.getByText(messages.passwordRequired)).toBeTruthy();
  });

  it('signs in on Enter and calls onSignedIn once', async () => {
    const logins = loginReplies(() => new Response(null, { status: 204 }));
    const onSignedIn = vi.fn();
    renderWithProviders(<LoginScreen onSignedIn={onSignedIn} />);
    await fill('ari', 'secret{Enter}');
    await waitFor(() => { expect(onSignedIn).toHaveBeenCalledTimes(1); });
    expect(JSON.parse(logins[0] ?? '')).toEqual({ username: 'ari', password: 'secret' });
  });

  it('does not post an empty form', async () => {
    const logins = loginReplies(() => new Response(null, { status: 204 }));
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    await submit();
    expect(logins).toHaveLength(0);
    expect(screen.getByText(messages.usernameRequired)).toBeTruthy();
  });

  it('shows one message for a wrong password and clears the password', async () => {
    loginReplies(() => fail(401, 'invalid_credentials'));
    const onSignedIn = vi.fn();
    renderWithProviders(<LoginScreen onSignedIn={onSignedIn} />);
    await fill('ari', 'wrong');
    await submit();
    expect((await screen.findByRole('alert')).textContent).toContain(messages.invalid.title);
    expect(screen.getByRole('alert').textContent).not.toContain('internal words');
    expect(screen.getByLabelText<HTMLInputElement>('Password').value).toBe('');
    expect(document.body.textContent).not.toContain('wrong');
    expect(onSignedIn).not.toHaveBeenCalled();
  });

  it('shows one generic message for 401 and any other 4xx, and a locked account looks the same', async () => {
    for (const status of [401, 400, 404]) {
      loginReplies(() => fail(status, 'whatever'));
      const { unmount } = renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
      await fill('ari', 'pw');
      await submit();
      expect((await screen.findByRole('alert')).textContent).toContain(messages.invalid.title);
      unmount();
    }
  });

  it('says it cannot sign in right now for 5xx and host_not_allowed, not that the password is wrong', async () => {
    for (const [status, code] of [[500, 'internal'], [503, 'unavailable'], [403, 'host_not_allowed']] as const) {
      loginReplies(() => fail(status, code));
      const { unmount } = renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
      await fill('ari', 'pw');
      await submit();
      const alert = await screen.findByTestId(loginTestIds.error);
      expect(alert.textContent).toContain(messages.server.body);
      expect(alert.textContent).toContain('e-9');
      expect(alert.textContent).not.toContain(messages.invalid.title);
      unmount();
    }
  });

  it('shows the wait on 429', async () => {
    loginReplies(() => fail(429, 'rate_limited'));
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    await fill('ari', 'pw');
    await submit();
    expect((await screen.findByRole('alert')).textContent).toContain(messages.tooMany.title);
    expect(screen.getByLabelText<HTMLInputElement>('Password').value).toBe('');
  });

  it('shows a separate message with the error ref on a network failure', async () => {
    setTransport((request) => (request.url === '/api/login' ? Promise.reject(new TypeError('offline')) : fixtureTransport(request)));
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    await fill('ari', 'pw');
    await submit();
    expect((await screen.findByRole('alert')).textContent).toContain(messages.network.title);
    expect(screen.getByLabelText<HTMLInputElement>('Password').value).toBe('');
  });

  it('posts once on a double click', async () => {
    let release: (response: Response) => void = () => undefined;
    const logins = loginReplies(() => new Promise<Response>((resolve) => { release = resolve; }));
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    await fill('ari', 'pw');
    const button = screen.getByRole('button', { name: 'Sign in' });
    await userEvent.dblClick(button);
    expect(logins).toHaveLength(1);
    expect(button.getAttribute('aria-busy')).toBe('true');
    await act(async () => { release(new Response(null, { status: 204 })); await Promise.resolve(); });
  });

  it('shows a notice for a second step and does not sign in', async () => {
    loginReplies(() => json(200, { second_factor: 'totp' }));
    const onSignedIn = vi.fn();
    renderWithProviders(<LoginScreen onSignedIn={onSignedIn} />);
    await fill('ari', 'pw');
    await submit();
    expect((await screen.findByTestId(loginTestIds.error)).textContent).toContain(messages.secondFactor.title);
    expect(onSignedIn).not.toHaveBeenCalled();
    expect(screen.queryByLabelText(/code/i)).toBeNull();
  });

  it('never puts the password in a toast, the cache or the URL', async () => {
    loginReplies(() => fail(401, 'invalid_credentials'));
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    await fill('ari', 'hunter2');
    await submit();
    await screen.findByRole('alert');
    expect(document.body.textContent).not.toContain('hunter2');
    expect(screen.getByLabelText<HTMLInputElement>('Password').value).toBe('');
    expect(window.location.href).not.toContain('hunter2');
    expect(JSON.stringify(Object.entries(window.localStorage))).not.toContain('hunter2');
  });
});

describe('session gate', () => {
  it('shows the login screen when unauthenticated and the app after sign-in', async () => {
    let signedIn = false;
    setTransport((request) => {
      if (request.url === '/api/login') { signedIn = true; return Promise.resolve(new Response(null, { status: 204 })); }
      if (request.url === '/api/me' && !signedIn) return Promise.resolve(fail(401, 'unauthenticated'));
      return fixtureTransport(request);
    });
    renderApp('/states');
    expect(await screen.findByRole('heading', { name: 'Sign in to Synapse console' })).toBeTruthy();
    await fill('ari', 'pw{Enter}');
    expect(await screen.findByRole('heading', { name: 'Panel states' })).toBeTruthy();
    expect(window.location.pathname).toBe('/states');
  });

  it('keeps the error screen for other session failures', async () => {
    setTransport(() => Promise.resolve(fail(500, 'internal')));
    renderApp('/desk');
    expect(await screen.findByText('Could not load your session.', undefined, { timeout: 5000 })).toBeTruthy();
    expect(screen.queryByLabelText('Username')).toBeNull();
  });

  it('signs out from the top bar and shows the login screen again', async () => {
    let signedOut = false;
    const calls: string[] = [];
    setTransport((request) => {
      calls.push(request.url);
      if (request.url === '/api/logout') { signedOut = true; return Promise.resolve(new Response(null, { status: 204 })); }
      if (request.url === '/api/me' && signedOut) return Promise.resolve(fail(401, 'unauthenticated'));
      return fixtureTransport(request);
    });
    renderApp('/states');
    await signOut();
    expect(await screen.findByRole('heading', { name: 'Sign in to Synapse console' })).toBeTruthy();
    expect(calls).toContain('/api/logout');
    expect(screen.queryByText(messages.sessionEnded)).toBeNull();
  });

  it('a deliberate sign-out is not a lost session, even when every other route answers 401 afterwards', async () => {
    let signedOut = false;
    setTransport((request) => {
      if (request.url === '/api/logout') { signedOut = true; return Promise.resolve(new Response(null, { status: 204 })); }
      if (signedOut && request.url !== '/api/health') return Promise.resolve(fail(401, 'unauthenticated'));
      return fixtureTransport(request);
    });
    setFixtureUser('supervisor');
    renderApp('/wall');
    await screen.findByRole('table', { name: 'Live calls' });
    await signOut();
    expect(await screen.findByRole('heading', { name: 'Sign in to Synapse console' })).toBeTruthy();
    await new Promise((resolve) => setTimeout(resolve, 150));
    expect(screen.queryByText(messages.sessionEnded)).toBeNull();
  });

  it('a 401 that lands after sign-out starts but before cleanup is not a lost session', async () => {
    let finishLogout: () => void = () => undefined;
    let signedOut = false;
    setTransport((request) => {
      if (request.url === '/api/logout') {
        signedOut = true;
        return new Promise<Response>((resolve) => { finishLogout = () => { resolve(new Response(null, { status: 204 })); }; });
      }
      if (signedOut && request.url.startsWith('/api/calls')) return Promise.resolve(fail(401, 'unauthenticated'));
      if (signedOut && request.url === '/api/me') return Promise.resolve(fail(401, 'unauthenticated'));
      return fixtureTransport(request);
    });
    setFixtureUser('supervisor');
    renderApp('/wall');
    await screen.findByRole('table', { name: 'Live calls' });
    await signOut();
    await waitFor(() => { expect(signedOut).toBe(true); });
    await apiRequest(endpoints.calls).catch(() => undefined);
    finishLogout();
    expect(await screen.findByRole('heading', { name: 'Sign in to Synapse console' })).toBeTruthy();
    await new Promise((resolve) => setTimeout(resolve, 150));
    expect(screen.queryByText(messages.sessionEnded)).toBeNull();
  });

  it('a failed logout leaves the user signed in, and a later real expiry still shows the notice', async () => {
    let expired = false;
    setTransport((request) => {
      if (request.url === '/api/logout') return Promise.resolve(fail(500, 'internal'));
      if (expired && request.url !== '/api/health') return Promise.resolve(fail(401, 'unauthenticated'));
      return fixtureTransport(request);
    });
    setFixtureUser('supervisor');
    renderApp('/wall');
    await screen.findByRole('table', { name: 'Live calls' });
    await signOut();
    await new Promise((resolve) => setTimeout(resolve, 150));
    expect(screen.getByRole('table', { name: 'Live calls' })).toBeTruthy();
    expired = true;
    await act(async () => { await apiRequest(endpoints.calls).catch(() => undefined); });
    expect(await screen.findByRole('heading', { name: 'Sign in to Synapse console' })).toBeTruthy();
    expect(screen.getAllByRole('status').some((node) => node.textContent.includes(messages.sessionEnded))).toBe(true);
  });

  it('tells the user when sign-in worked but /api/me still answers 401', async () => {
    setTransport((request) => {
      if (request.url === '/api/login') return Promise.resolve(new Response(null, { status: 204 }));
      if (request.url === '/api/me') return Promise.resolve(fail(401, 'unauthenticated'));
      return fixtureTransport(request);
    });
    renderApp('/states');
    await screen.findByRole('heading', { name: 'Sign in to Synapse console' });
    await fill('ari', 'pw{Enter}');
    const lost = await screen.findByTestId(loginTestIds.sessionLost);
    expect(lost.textContent).toContain('Signed in, but this browser did not keep the session. Open the console at exactly the address printed when the stack started (for example http://127.0.0.1:<port>), not at a different host name.');
    expect(lost.querySelector('[role="alert"]')).toBeTruthy();
    expect(screen.queryByTestId(loginTestIds.error)).toBeNull();
    expect(screen.getByLabelText<HTMLInputElement>('Password').value).toBe('');
  });
});

describe('dev banner', () => {
  const health = (devBanner: boolean | 'fail') => {
    setTransport((request) => {
      if (request.url !== '/api/health') return fixtureTransport(request);
      return Promise.resolve(devBanner === 'fail' ? fail(500, 'internal') : json(200, { ok: true, dev_banner: devBanner, extra: 1 }));
    });
  };

  it('warns about the demo posture when /api/health says dev_banner', async () => {
    health(true);
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    const banner = await screen.findByTestId(loginTestIds.devBanner);
    expect(banner.textContent).toBe(`Test setup: this page runs without encryption on this computer only. Open it at exactly ${window.location.origin}.`);
  });

  it('shows the banner from the fixture health answer', async () => {
    setTransport(undefined);
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    expect(await screen.findByTestId(loginTestIds.devBanner)).toBeTruthy();
  });

  it('shows nothing extra when dev_banner is false or the health call fails, and still signs in', async () => {
    for (const answer of [false, 'fail'] as const) {
      health(answer);
      const onSignedIn = vi.fn();
      const { unmount } = renderWithProviders(<LoginScreen onSignedIn={onSignedIn} />);
      await new Promise((resolve) => setTimeout(resolve, 100));
      expect(screen.queryByTestId(loginTestIds.devBanner)).toBeNull();
      await fill('ari', 'pw{Enter}');
      await waitFor(() => { expect(onSignedIn).toHaveBeenCalledTimes(1); });
      unmount();
    }
  });

  it('exposes the form hooks', async () => {
    loginReplies(() => fail(401, 'invalid_credentials'));
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    expect(screen.getByTestId(loginTestIds.username)).toBe(screen.getByLabelText('Username'));
    expect(screen.getByTestId(loginTestIds.password)).toBe(screen.getByLabelText('Password'));
    expect(screen.getByTestId(loginTestIds.submit)).toBe(screen.getByRole('button', { name: 'Sign in' }));
    await fill('ari', 'x{Enter}');
    expect((await screen.findByTestId(loginTestIds.error)).textContent).toContain(messages.invalid.title);
  });
});

describe('global 401', () => {
  /** Signed in at the start unless `valid` is false; every /api call but login and health answers 401 while it is. */
  function session(valid: boolean) {
    const state = { valid };
    setTransport((request) => {
      if (request.url === '/api/login') {
        if (request.body?.includes('wrong')) return Promise.resolve(fail(401, 'unauthenticated'));
        state.valid = true;
        return Promise.resolve(new Response(null, { status: 204 }));
      }
      if (request.url === '/api/health') return fixtureTransport(request);
      return state.valid ? fixtureTransport(request) : Promise.resolve(fail(401, 'unauthenticated'));
    });
    return state;
  }

  it('returns to the sign-in form with a note, then back to the same route after sign-in', async () => {
    const state = session(true);
    setFixtureUser('supervisor');
    renderApp('/wall');
    await screen.findByRole('table', { name: 'Live calls' });
    state.valid = false;
    await act(async () => { await apiRequest(endpoints.calls).catch(() => undefined); });
    expect(await screen.findByRole('heading', { name: 'Sign in to Synapse console' })).toBeTruthy();
    expect(screen.getAllByRole('status').some((node) => node.textContent.includes(messages.sessionEnded))).toBe(true);
    expect(window.location.pathname).toBe('/wall');
    await fill('ari', 'pw{Enter}');
    expect(await screen.findByRole('table', { name: 'Live calls' })).toBeTruthy();
    expect(window.location.pathname).toBe('/wall');
    expect(screen.queryByText(messages.sessionEnded)).toBeNull();
  });

  it('keeps a wrong password on the form: a 401 from sign-in is not a lost session', async () => {
    session(false);
    renderApp('/wall');
    expect(await screen.findByRole('heading', { name: 'Sign in to Synapse console' })).toBeTruthy();
    expect(screen.queryByText(messages.sessionEnded)).toBeNull();
    await fill('ari', 'wrong{Enter}');
    await screen.findByTestId(loginTestIds.error);
    expect(screen.getByRole('heading', { name: 'Sign in to Synapse console' })).toBeTruthy();
    expect(screen.queryByText(messages.sessionEnded)).toBeNull();
    expect(window.location.pathname).toBe('/wall');
  });
});

describe('login screen: recent usernames', () => {
  const stored = () => window.localStorage.getItem('synapse.recent-usernames');
  const clear = messages.clearRecent;

  it('offers remembered names as suggestions on the username field (a combobox), filtered by what is typed', async () => {
    const user = userEvent.setup();
    rememberUsername('bea');
    rememberUsername('ari');
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    const field = await screen.findByRole('combobox', { name: 'Username' }); // the sign-in combobox loads lazily (ui/LazyAutocomplete)
    expect(field.getAttribute('autocomplete')).toBe('username');
    await user.type(field, 'a');
    const list = await screen.findByRole('listbox', { name: messages.recentUsernames });
    expect(within(list).getAllByRole('option').map((o) => o.textContent)).toEqual(['ari']);
    await user.keyboard('{ArrowDown}{Enter}');
    expect((field as HTMLInputElement).value).toBe('ari');
  });

  it('is a plain text field when nothing is remembered', () => {
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    expect(screen.getByRole('textbox', { name: 'Username' })).toBeTruthy();
    expect(screen.queryByRole('combobox')).toBeNull();
  });

  it('hides Clear when nothing is remembered', () => {
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    expect(screen.queryByRole('button', { name: clear })).toBeNull();
  });

  it('clears the remembered names when Clear is clicked', async () => {
    rememberUsername('ari');
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    await userEvent.click(screen.getByRole('button', { name: clear }));
    expect(stored()).toBeNull();
    expect(screen.queryByRole('combobox', { name: 'Username' })).toBeNull();
    expect(screen.queryByRole('button', { name: clear })).toBeNull();
  });

  it('remembers the username after a successful sign-in, and stores no password', async () => {
    loginReplies(() => new Response(null, { status: 204 }));
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    await fill('ari', 'hunter2-secret{Enter}');
    await waitFor(() => { expect(readRecentUsernames()).toEqual(['ari']); });
    expect(stored()).not.toContain('hunter2-secret');
    expect(JSON.stringify(window.localStorage)).not.toContain('hunter2-secret');
  });

  it.each([[401, 'invalid_credentials'], [429, 'too_many'], [500, 'internal']])('does not remember on a %i', async (status, code) => {
    loginReplies(() => fail(status, code));
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    await fill('ari', 'pw{Enter}');
    await screen.findByTestId(loginTestIds.error);
    expect(stored()).toBeNull();
  });

  it('does not remember when a second step is needed', async () => {
    loginReplies(() => json(200, { second_factor: 'totp' }));
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    await fill('ari', 'pw{Enter}');
    await screen.findByTestId(loginTestIds.error);
    expect(stored()).toBeNull();
  });
});
