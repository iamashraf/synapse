import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport, type Transport } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { forgetRecentUsernames, readRecentUsernames } from '@/auth';
import { testQueryClient } from '@/test/helpers';
import { RouterProvider, ToastProvider } from '@/ui';
import ActivateScreen from './ActivateScreen';
import { FIXTURE_INVITE, resetFixtureInvites, withActivateFixtures } from './fixtureApi';
import { formatInviteCode } from './inviteCode';
import { messages } from './messages';

// These tests type passwords key by key and wait for several screens: under a loaded machine the defaults (the 5 s default for a test) are too tight.
// Only the limit is longer; every assertion is the same (the 5 s query wait is set in src/test/setup.ts).
vi.setConfig({ testTimeout: 20_000 });

// Obvious placeholders: nothing here resembles a real password or invite.
const GOOD = 'placeholder-pass-1234';
const SAME = 'aaaaaaaaaaaaaa';

function renderScreen(transport: Transport = withActivateFixtures(fixtureTransport)) {
  setTransport(transport);
  window.history.replaceState(null, '', '/activate');
  const client = testQueryClient();
  const view = render(
    <QueryClientProvider client={client}>
      <RouterProvider>
        <ToastProvider>
          <ActivateScreen />
        </ToastProvider>
      </RouterProvider>
    </QueryClientProvider>,
  );
  return { client, ...view };
}

const label = (text: string) => screen.getByLabelText(text);
async function fill(o: { user?: string; code?: string; pw?: string; rep?: string } = {}) {
  await userEvent.type(label(messages.username), o.user ?? 'new.agent');
  await userEvent.type(label(messages.code), o.code ?? FIXTURE_INVITE);
  await userEvent.type(label(messages.password), o.pw ?? GOOD);
  await userEvent.type(label(messages.repeat), o.rep ?? o.pw ?? GOOD);
}
const submit = () => userEvent.click(screen.getByRole('button', { name: messages.submit }));

beforeEach(() => { resetFixtureInvites(); forgetRecentUsernames(); });
afterEach(() => { forgetRecentUsernames(); });

describe('formatInviteCode', () => {
  it('groups, upper-cases, drops dashes and spaces, and stops at 16', () => {
    expect(formatInviteCode('abcd2345efghjk67')).toBe('ABCD-2345-EFGH-JK67');
    expect(formatInviteCode('abcd-2345 efgh-jk67-zzzz')).toBe('ABCD-2345-EFGH-JK67');
    expect(formatInviteCode('ab')).toBe('AB');
    expect(formatInviteCode('')).toBe('');
  });
});

describe('activate screen: form', () => {
  it('has a skip link, main, one h1, one primary button, focus on the username', () => {
    renderScreen();
    expect(screen.getByRole('heading', { level: 1, name: messages.title })).toBeTruthy();
    expect(screen.getByRole('main')).toBeTruthy();
    expect(screen.getByRole('link', { name: messages.skip }).getAttribute('href')).toBe('#main');
    expect(document.activeElement).toBe(label(messages.username));
    expect(label(messages.username).getAttribute('autocomplete')).toBe('username');
    expect(label(messages.password).getAttribute('autocomplete')).toBe('new-password');
  });

  it('masks both passwords until Show passwords is on, then masks again', async () => {
    renderScreen();
    expect(label(messages.password).getAttribute('type')).toBe('password');
    expect(label(messages.repeat).getAttribute('type')).toBe('password');
    const toggle = screen.getByRole('button', { name: messages.show });
    expect(toggle.getAttribute('aria-pressed')).toBe('false');
    await userEvent.click(toggle);
    expect(label(messages.password).getAttribute('type')).toBe('text');
    expect(toggle.getAttribute('aria-pressed')).toBe('true');
    await userEvent.click(toggle);
    expect(label(messages.repeat).getAttribute('type')).toBe('password');
  });

  it('groups a pasted code with or without dashes, in any case', async () => {
    renderScreen();
    await userEvent.click(label(messages.code));
    await userEvent.paste('abcd2345efghjk67');
    expect((label(messages.code) as HTMLInputElement).value).toBe('ABCD-2345-EFGH-JK67');
  });

  it('ticks the rules as the password is typed', async () => {
    renderScreen();
    const rows = () => screen.getAllByRole('listitem').map((li) => li.getAttribute('data-state'));
    expect(rows()).toEqual(['unmet', 'unmet', 'unmet']);
    await userEvent.type(label(messages.username), 'new.agent');
    await userEvent.type(label(messages.password), SAME);
    expect(rows()).toEqual(['met', 'unmet', 'met']);
    await userEvent.clear(label(messages.password));
    await userEvent.type(label(messages.password), 'new.agent-and-more-1234');
    expect(rows()).toEqual(['met', 'met', 'unmet']);
    await userEvent.clear(label(messages.password));
    await userEvent.type(label(messages.password), GOOD);
    expect(rows()).toEqual(['met', 'met', 'met']);
    expect(screen.getAllByText(messages.met.trim(), { selector: '.sr' })).toHaveLength(3);
  });

  it('tabs username, code, password, repeat in order', async () => {
    renderScreen();
    await userEvent.tab();
    expect(document.activeElement).toBe(label(messages.code));
    await userEvent.tab();
    expect(document.activeElement).toBe(label(messages.password));
    await userEvent.tab();
    expect(document.activeElement).toBe(label(messages.repeat));
  });

  it('says what is missing and focuses the first empty field', async () => {
    renderScreen();
    await userEvent.type(label(messages.username), 'new.agent');
    await submit();
    expect(screen.getByText(messages.codeRequired)).toBeTruthy();
    expect(document.activeElement).toBe(label(messages.code));
    expect(label(messages.code).getAttribute('aria-invalid')).toBe('true');
  });

  it('catches mismatched passwords before sending anything', async () => {
    const calls = vi.fn();
    renderScreen((request) => { calls(request.url); return withActivateFixtures(fixtureTransport)(request); });
    await fill({ pw: GOOD, rep: `${GOOD}x` });
    await submit();
    expect(screen.getByText(messages.mismatch)).toBeTruthy();
    expect(document.activeElement).toBe(label(messages.repeat));
    expect(calls).not.toHaveBeenCalled();
  });
});

describe('activate screen: outcomes', () => {
  it('sends snake_case, ends on the done state, empties the secrets and goes to sign in', async () => {
    const bodies: string[] = [];
    const base = withActivateFixtures(fixtureTransport);
    const { client } = renderScreen((request) => { bodies.push(request.body ?? ''); return base(request); });
    await fill();
    await submit();
    expect(await screen.findByRole('heading', { name: messages.doneTitle })).toBeTruthy();
    expect(JSON.parse(bodies[0] ?? '{}')).toEqual({ username: 'new.agent', invite_code: FIXTURE_INVITE, new_password: GOOD });
    expect(document.activeElement).toBe(screen.getByRole('heading', { name: messages.doneTitle }));
    expect(screen.queryByLabelText(messages.password)).toBeNull();
    expect(document.body.textContent).not.toContain(GOOD);
    expect(document.body.textContent).not.toContain(FIXTURE_INVITE);
    expect(screen.getByText(messages.doneBody('new.agent'))).toBeTruthy();
    expect(client.getQueryCache().getAll()).toHaveLength(0);
    expect(readRecentUsernames()).toEqual(['new.agent']);
    await userEvent.click(screen.getByRole('button', { name: messages.goToSignIn }));
    expect(window.location.pathname).toBe('/');
  });

  it('submits on Enter', async () => {
    renderScreen();
    await fill({ rep: `${GOOD}{Enter}` });
    expect(await screen.findByRole('heading', { name: messages.doneTitle })).toBeTruthy();
  });

  it('shows one sentence on the code field for a wrong code, and nothing on the username', async () => {
    renderScreen();
    await fill({ code: 'ZZZZ-2345-EFGH-JK67' });
    await submit();
    expect(await screen.findByText(messages.invalidInvite)).toBeTruthy();
    expect(label(messages.code).getAttribute('aria-invalid')).toBe('true');
    expect(label(messages.username).getAttribute('aria-invalid')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(document.activeElement).toBe(label(messages.code));
    // the person can fix the code and try again with the same form
    await userEvent.clear(label(messages.code));
    await userEvent.type(label(messages.code), FIXTURE_INVITE);
    expect(screen.queryByText(messages.invalidInvite)).toBeNull();
    await submit();
    expect(await screen.findByRole('heading', { name: messages.doneTitle })).toBeTruthy();
  });

  it('refuses an invite that was already used, with the same sentence', async () => {
    renderScreen();
    await fill();
    await submit();
    await screen.findByRole('heading', { name: messages.doneTitle });
    renderScreen();
    await fill();
    await submit();
    expect(await screen.findByText(messages.invalidInvite)).toBeTruthy();
  });

  it('lists the weak-password reasons and marks the failing rules', async () => {
    renderScreen();
    await fill({ pw: SAME });
    await submit();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(messages.weak.title);
    expect(alert.textContent).toContain(messages.rules.too_few_distinct);
    expect(alert.textContent).not.toContain(messages.rules.length);
    expect(screen.getAllByRole('listitem').filter((li) => li.getAttribute('data-state') === 'fail')).toHaveLength(1);
    expect(document.activeElement).toBe(label(messages.password));
  });

  it('says too many attempts on a 429', async () => {
    renderScreen();
    await fill({ user: 'rate.limited' });
    await submit();
    expect((await screen.findByRole('alert')).textContent).toContain(messages.tooMany.title);
  });

  it('says the server is unreachable on a network failure and keeps the form', async () => {
    renderScreen(() => Promise.reject(new TypeError('offline')));
    await fill();
    await submit();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(messages.network.title);
    expect(alert.textContent).toContain('not activated');
    expect(label(messages.username)).toBeTruthy();
  });

  it('shows the error ref on a server error', async () => {
    renderScreen((request) => withActivateFixtures(fixtureTransport)({ ...request, scenario: 'error' }));
    await fill();
    await submit();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(messages.server.title);
    expect(alert.textContent).toContain('e-7f31c2');
  });

  it('ignores a second click while the first call is out', async () => {
    const calls = vi.fn();
    const base = withActivateFixtures(fixtureTransport);
    renderScreen((request) => { calls(); return base(request); });
    await fill();
    const button = screen.getByRole('button', { name: messages.submit });
    await userEvent.dblClick(button);
    await screen.findByRole('heading', { name: messages.doneTitle });
    expect(calls).toHaveBeenCalledTimes(1);
  });

  it('never writes a typed secret to the console', async () => {
    const spies = (['log', 'info', 'warn', 'error', 'debug'] as const).map((name) => vi.spyOn(console, name).mockImplementation(() => undefined));
    renderScreen();
    await fill({ pw: SAME });
    await submit();
    await screen.findByRole('alert');
    await userEvent.clear(label(messages.password));
    await userEvent.type(label(messages.password), GOOD);
    await userEvent.clear(label(messages.repeat));
    await userEvent.type(label(messages.repeat), GOOD);
    await submit();
    await waitFor(() => { expect(screen.getByRole('heading', { name: messages.doneTitle })).toBeTruthy(); });
    const printed = JSON.stringify(spies.flatMap((spy) => spy.mock.calls));
    for (const secret of [GOOD, SAME, FIXTURE_INVITE]) expect(printed).not.toContain(secret);
  });
});
