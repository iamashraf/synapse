import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { setTransport, setUnauthenticatedHandler, type Transport } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { AuthProvider, useSession } from '@/auth';
import { renderApp, testQueryClient } from '@/test/helpers';
import { RouterProvider, ToastProvider } from '@/ui';
import { FIXTURE_CURRENT, withPasswordFixtures } from './fixtureApi';
import { messages } from './messages';
import SetPasswordScreen from './SetPasswordScreen';
import SettingsScreen from './SettingsScreen';

// Obvious placeholders: nothing here resembles a real password.
const GOOD = 'placeholder-new-5678';
const SAME = 'aaaaaaaaaaaaaa';

function Ready({ children }: { readonly children: ReactNode }) {
  return useSession().status === 'ready' ? <>{children}</> : null;
}

async function renderScreen(ui: ReactNode, transport: Transport = withPasswordFixtures(fixtureTransport)) {
  setTransport(transport);
  const client = testQueryClient();
  const view = render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <RouterProvider>
          <ToastProvider>
            <Ready>{ui}</Ready>
          </ToastProvider>
        </RouterProvider>
      </AuthProvider>
    </QueryClientProvider>,
  );
  await screen.findByLabelText(messages.current);
  return { client, ...view };
}

const label = (text: string) => screen.getByLabelText(text);
async function fill(o: { cur?: string; pw?: string; rep?: string } = {}) {
  await userEvent.type(label(messages.current), o.cur ?? FIXTURE_CURRENT);
  await userEvent.type(label(messages.password), o.pw ?? GOOD);
  await userEvent.type(label(messages.repeat), o.rep ?? o.pw ?? GOOD);
}
const save = () => userEvent.click(screen.getByRole('button', { name: messages.save }));
const settings = () => <SettingsScreen theme="system" onThemeChange={() => undefined} />;

describe('settings screen', () => {
  it('shows the h1, a Password panel and an Appearance panel', async () => {
    await renderScreen(settings());
    expect(screen.getByRole('heading', { level: 1, name: messages.title })).toBeTruthy();
    expect(screen.getByRole('heading', { name: messages.passwordPanel })).toBeTruthy();
    expect(screen.getByRole('heading', { name: messages.appearance })).toBeTruthy();
    expect(screen.getAllByRole('button', { name: messages.save })).toHaveLength(1);
  });

  it('is the /settings route in the app, for any signed-in role, and changes the theme there', async () => {
    renderApp('/settings');
    expect(await screen.findByRole('heading', { level: 1, name: messages.title })).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Dark' }));
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    expect(screen.getByRole('button', { name: 'Dark' }).getAttribute('aria-pressed')).toBe('true');
    await userEvent.click(screen.getByRole('button', { name: 'System' }));
    expect(document.documentElement.getAttribute('data-theme')).toBeNull();
  });

  it('reports a theme change through the callback and shows the current choice', async () => {
    const onThemeChange = vi.fn();
    await renderScreen(<SettingsScreen theme="light" onThemeChange={onThemeChange} />);
    expect(screen.getByRole('button', { name: 'Light' }).getAttribute('aria-pressed')).toBe('true');
    await userEvent.click(screen.getByRole('button', { name: 'Dark' }));
    expect(onThemeChange).toHaveBeenCalledWith('dark');
  });

  it('masks passwords until the toggle is on', async () => {
    await renderScreen(settings());
    for (const name of [messages.current, messages.password, messages.repeat]) expect(label(name).getAttribute('type')).toBe('password');
    expect(label(messages.current).getAttribute('autocomplete')).toBe('current-password');
    expect(label(messages.password).getAttribute('autocomplete')).toBe('new-password');
    await userEvent.click(screen.getByRole('button', { name: messages.show }));
    expect(label(messages.password).getAttribute('type')).toBe('text');
    await userEvent.click(screen.getByRole('button', { name: messages.show }));
    expect(label(messages.password).getAttribute('type')).toBe('password');
  });

  it('ticks the four rules, including differs from the current password', async () => {
    await renderScreen(settings());
    const rows = () => screen.getAllByRole('listitem').map((li) => li.getAttribute('data-state'));
    expect(rows()).toEqual(['unmet', 'unmet', 'unmet', 'unmet']);
    await userEvent.type(label(messages.current), 'old-placeholder-1');
    await userEvent.type(label(messages.password), SAME);
    expect(rows()).toEqual(['met', 'unmet', 'met', 'met']);
    await userEvent.clear(label(messages.password));
    await userEvent.type(label(messages.password), 'old-placeholder-1');
    expect(rows()).toEqual(['met', 'met', 'met', 'unmet']);
  });

  it('changes the password: toast, emptied fields, focus on the h1, and a fresh /api/me read', async () => {
    const meReads = vi.fn();
    const bodies: string[] = [];
    const base = withPasswordFixtures(fixtureTransport);
    const { client } = await renderScreen(settings(), (request) => {
      if (request.url === '/api/me') meReads();
      if (request.url === '/api/me/password') bodies.push(request.body ?? '');
      return base(request);
    });
    const before = meReads.mock.calls.length;
    await fill();
    await save();
    expect(await screen.findByText(messages.changed.title)).toBeTruthy();
    expect(JSON.parse(bodies[0] ?? '{}')).toEqual({ current: FIXTURE_CURRENT, new: GOOD });
    expect(meReads.mock.calls.length).toBe(before + 1);
    for (const name of [messages.current, messages.password, messages.repeat]) expect((label(name) as HTMLInputElement).value).toBe('');
    expect(document.activeElement).toBe(screen.getByRole('heading', { level: 1, name: messages.title }));
    expect(document.body.textContent).not.toContain(GOOD);
    const cached = JSON.stringify(client.getQueryCache().getAll().map((q) => [q.queryKey, q.state.data]));
    expect(cached).not.toContain(GOOD);
    expect(cached).not.toContain(FIXTURE_CURRENT);
  });

  it('puts a wrong current password on its field and does not treat it as a lost session', async () => {
    const lost = vi.fn();
    setUnauthenticatedHandler(lost);
    await renderScreen(settings());
    await fill({ cur: 'wrong-placeholder-0' });
    await save();
    expect(await screen.findByText(messages.wrongCurrent)).toBeTruthy();
    expect(label(messages.current).getAttribute('aria-invalid')).toBe('true');
    expect(document.activeElement).toBe(label(messages.current));
    expect(lost).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: messages.passwordPanel })).toBeTruthy();
    setUnauthenticatedHandler(undefined);
  });

  it('lists weak reasons and marks the failing rules', async () => {
    await renderScreen(settings());
    await fill({ pw: SAME });
    await save();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(messages.weak.title);
    expect(alert.textContent).toContain(messages.rules.too_few_distinct);
    expect(screen.getAllByRole('listitem').filter((li) => li.getAttribute('data-state') === 'fail')).toHaveLength(1);
    expect(document.activeElement).toBe(label(messages.password));
  });

  it('refuses the current password as the new one', async () => {
    await renderScreen(settings());
    await fill({ pw: FIXTURE_CURRENT });
    await save();
    expect((await screen.findByRole('alert')).textContent).toContain(messages.rules.same_as_current);
  });

  it('catches mismatched passwords before sending', async () => {
    const calls = vi.fn();
    const base = withPasswordFixtures(fixtureTransport);
    await renderScreen(settings(), (request) => { if (request.url === '/api/me/password') calls(); return base(request); });
    await fill({ rep: `${GOOD}x` });
    await save();
    expect(screen.getByText(messages.mismatch)).toBeTruthy();
    expect(document.activeElement).toBe(label(messages.repeat));
    expect(calls).not.toHaveBeenCalled();
  });

  it('asks for the current password first when the form is empty', async () => {
    await renderScreen(settings());
    await save();
    expect(screen.getByText(messages.currentRequired)).toBeTruthy();
    expect(document.activeElement).toBe(label(messages.current));
  });

  it('says too many attempts on a 429', async () => {
    const base = withPasswordFixtures(fixtureTransport);
    await renderScreen(settings(), (request) => request.url === '/api/me/password'
      ? Promise.resolve(new Response(JSON.stringify({ error: { code: 'rate_limited', message: 'x', ref: 'e-1' } }), { status: 429, headers: { 'Retry-After': '30' } }))
      : base(request));
    await fill();
    await save();
    expect((await screen.findByRole('alert')).textContent).toContain(messages.tooMany.title);
  });

  it('says nothing changed on a network failure and on a server error', async () => {
    const base = withPasswordFixtures(fixtureTransport);
    const { unmount } = await renderScreen(settings(), (request) => request.url === '/api/me/password' ? Promise.reject(new TypeError('offline')) : base(request));
    await fill();
    await save();
    expect((await screen.findByRole('alert')).textContent).toContain(messages.network.title);
    unmount();
    await renderScreen(settings(), (request) => base(request.url === '/api/me/password' ? { ...request, scenario: 'error' } : request));
    await fill();
    await save();
    await waitFor(() => { expect(screen.getByRole('alert').textContent).toContain(messages.server.title); });
    expect(screen.getByRole('alert').textContent).toContain('e-7f31c2');
  });

  it('never writes a typed secret to the console', async () => {
    const spies = (['log', 'info', 'warn', 'error', 'debug'] as const).map((name) => vi.spyOn(console, name).mockImplementation(() => undefined));
    await renderScreen(settings());
    await fill({ cur: 'wrong-placeholder-0', pw: SAME });
    await save();
    await screen.findByText(messages.wrongCurrent);
    const printed = JSON.stringify(spies.flatMap((spy) => spy.mock.calls));
    for (const secret of ['wrong-placeholder-0', SAME]) expect(printed).not.toContain(secret);
  });
});

describe('set your password (must-change presentation)', () => {
  it('shows the card with the h1 focused, the signed-in name, Sign out and the one primary button', async () => {
    const onSignOut = vi.fn();
    await renderScreen(<SetPasswordScreen onSignOut={onSignOut} />);
    const h1 = screen.getByRole('heading', { level: 1, name: messages.mustTitle });
    expect(document.activeElement).toBe(h1);
    expect(screen.getByText(messages.mustLead)).toBeTruthy();
    expect(screen.getByText(messages.currentHint)).toBeTruthy();
    expect(screen.getByRole('main')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: messages.signOut }));
    expect(onSignOut).toHaveBeenCalledOnce();
  });

  it('sets the password with the same form and rules', async () => {
    await renderScreen(<SetPasswordScreen onSignOut={() => undefined} />);
    await fill();
    await userEvent.click(screen.getByRole('button', { name: messages.mustSubmit }));
    expect(await screen.findByText(messages.changed.title)).toBeTruthy();
    expect((label(messages.password) as HTMLInputElement).value).toBe('');
  });

  it('shows a wrong current password on its field', async () => {
    await renderScreen(<SetPasswordScreen onSignOut={() => undefined} />);
    await fill({ cur: 'wrong-placeholder-0' });
    await userEvent.click(screen.getByRole('button', { name: messages.mustSubmit }));
    expect(await screen.findByText(messages.wrongCurrent)).toBeTruthy();
  });
});
