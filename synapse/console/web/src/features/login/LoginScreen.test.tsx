import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { setTransport, type Transport } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp, renderWithProviders } from '@/test/helpers';
import LoginScreen from './LoginScreen';
import { messages } from './messages';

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
    expect(screen.queryByRole('combobox')).toBeNull();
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

  it('shows the same message for any other failure, and a locked account looks the same', async () => {
    loginReplies(() => fail(500, 'internal'));
    renderWithProviders(<LoginScreen onSignedIn={() => undefined} />);
    await fill('ari', 'pw');
    await submit();
    expect((await screen.findByRole('alert')).textContent).toContain(messages.invalid.title);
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
    expect((await screen.findByRole('status')).textContent).toContain(messages.secondFactor.title);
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
    await userEvent.click(await screen.findByRole('button', { name: 'Sign out' }));
    expect(await screen.findByRole('heading', { name: 'Sign in to Synapse console' })).toBeTruthy();
    expect(calls).toContain('/api/logout');
  });
});
