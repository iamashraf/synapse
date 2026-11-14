import { QueryClient } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport, type Scenario, type Transport } from '@/api';
import { App } from '@/app/App';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { idleSource, renderApp } from '@/test/helpers';
import { resetUsersFixtures, setUsersFixtureViewer, withUsersFixtures } from './fixtureApi';
import { messages, problemFor } from './messages';
import './queries';

const FAKE_CODE = 'ABCD-2345-EFGH-JK67';
const base: Transport = withUsersFixtures(fixtureTransport);
const withScenario = (path: RegExp, scenario: Scenario) => { setTransport((req) => base(path.test(req.url) ? { ...req, scenario } : req)); };
const failing = (method: string, path: RegExp, status: number, code: string): Transport => (req) =>
  req.method === method && path.test(req.url)
    ? Promise.resolve(new Response(JSON.stringify({ error: { code, message: 'server words', ref: 'e-9' } }), { status }))
    : base(req);

const table = () => screen.findByRole('table', { name: 'Users list' });
const rowOf = async (name: string) => {
  const row = within(await table()).getAllByRole('row').find((r) => within(r).queryByText(name));
  if (!row) throw new Error(`no row for ${name}`);
  return row;
};
const rowNow = (name: string) => {
  const row = within(screen.getByRole('table', { name: 'Users list' })).getAllByRole('row').find((r) => within(r).queryByText(name));
  if (!row) throw new Error(`no row for ${name}`);
  return row;
};
const buttonsIn = (row: HTMLElement) => within(row).queryAllByRole('button').map((b) => b.getAttribute('aria-label') ?? b.textContent);
const dialogEl = () => screen.findByRole('dialog');
const clipboard = { writeText: vi.fn<(text: string) => Promise<void>>() };

beforeEach(() => {
  resetUsersFixtures();
  setTransport(base);
  clipboard.writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', { value: clipboard, configurable: true });
  setFixtureUser('admin');
});

async function createUser(name: string) {
  renderApp('/users');
  await userEvent.click(await screen.findByRole('button', { name: 'Add supervisor' }));
  const dialog = await dialogEl();
  await userEvent.type(within(dialog).getByLabelText('Username'), name);
  await userEvent.click(within(dialog).getByRole('button', { name: 'Create user' }));
  return screen.findByRole('dialog', { name: `Invite for ${name}` });
}

describe('users list by viewer', () => {
  it('admin sees everyone, with buttons only where the server allows them', async () => {
    renderApp('/users');
    await screen.findByRole('heading', { level: 1, name: 'Users' });
    expect(buttonsIn(await rowOf('a.khan'))).toEqual(['Reset password for a.khan', 'Disable a.khan', 'Assign a team to a.khan']);
    expect(buttonsIn(await rowOf('marta.l'))).toEqual(['Reset password for marta.l', 'Disable marta.l', 'Change roles of marta.l', 'Assign a team to marta.l']);
    expect(buttonsIn(await rowOf('r.silva'))).toEqual(['Enable r.silva', 'Assign a team to r.silva']);
    expect(buttonsIn(await rowOf('demo-admin'))).toEqual([]);
    expect(buttonsIn(await rowOf('priya.raman'))).toEqual([]);
    expect(screen.getByRole('button', { name: 'Add supervisor' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Teams' })).toBeTruthy();
  });

  it('shows Active, Invited with time left, Invite expired with the time, and Disabled in words', async () => {
    renderApp('/users');
    expect(within(await rowOf('a.khan')).getByText('Active')).toBeTruthy();
    const invited = within(await rowOf('j.okafor'));
    expect(invited.getByText('Invited')).toBeTruthy();
    expect(invited.getByText(/expires in 2\d h|expires in 22 h 5\d min/)).toBeTruthy();
    expect(invited.getByRole('button', { name: 'Send a new invite to j.okafor' })).toBeTruthy();
    const expired = within(await rowOf('l.fischer'));
    expect(expired.getByText('Invite expired')).toBeTruthy();
    expect(expired.getByRole('button', { name: 'Send a new invite to l.fischer' })).toBeTruthy();
    expect(within(await rowOf('r.silva')).getByText('Disabled')).toBeTruthy();
  });

  it('shows a supervisor only the agents of their own team, with no team controls', async () => {
    setFixtureUser('supervisor');
    renderApp('/users');
    await rowOf('a.khan');
    expect(within(await table()).queryByText('n.vega')).toBeNull();
    expect(within(await table()).queryByText('marta.l')).toBeNull();
    expect(buttonsIn(await rowOf('m.ortiz'))).toEqual(['Send a new invite to m.ortiz', 'Disable m.ortiz']);
    expect(buttonsIn(await rowOf('a.khan'))).toEqual(['Reset password for a.khan', 'Disable a.khan']);
    expect(screen.getByRole('button', { name: 'Add agent' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Teams' })).toBeNull();
    expect(screen.queryByRole('button', { name: /Assign a team/ })).toBeNull();
  });

  it('shows a superuser the admins, and asks for the typed username before disabling one', async () => {
    setUsersFixtureViewer('superuser');
    renderApp('/users');
    expect(buttonsIn(await rowOf('priya.raman'))).toContain('Disable priya.raman');
    expect(buttonsIn(await rowOf('a.khan'))).toEqual([]);
    await userEvent.click(within(await rowOf('priya.raman')).getByRole('button', { name: 'Disable priya.raman' }));
    const dialog = await dialogEl();
    const confirm = within(dialog).getByRole('button', { name: 'Disable priya.raman' });
    expect(confirm.getAttribute('aria-disabled')).toBe('true');
    await userEvent.type(within(dialog).getByRole('textbox'), 'priya.raman');
    expect(confirm.getAttribute('aria-disabled')).toBeNull();
    await userEvent.click(confirm);
    expect(await screen.findByText('priya.raman is disabled.')).toBeTruthy();
  });
});

describe('list states', () => {
  it('shows the empty state with one default-weight Add button', async () => {
    withScenario(/\/api\/users/, 'empty');
    renderApp('/users');
    expect(await screen.findByText('No people to manage yet')).toBeTruthy();
    expect(screen.getAllByRole('button', { name: 'Add supervisor' })).toHaveLength(2);
  });

  it('shows the error with a reference and retries', async () => {
    withScenario(/\/api\/users/, 'error');
    renderApp('/users');
    expect(await screen.findByText('Could not load users.')).toBeTruthy();
    expect(screen.getByText('Error ref e-7f31c2')).toBeTruthy();
    setTransport(base);
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await rowOf('a.khan');
  });

  it('shows a forbidden notice and no header buttons when the server refuses', async () => {
    withScenario(/\/api\/users/, 'forbidden');
    renderApp('/users');
    expect(await screen.findByText(/The users page needs/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Add/ })).toBeNull();
  });

  it('shows a skeleton while loading', async () => {
    withScenario(/\/api\/users/, 'hang');
    renderApp('/users');
    expect(await screen.findByRole('status', { name: 'Loading users' })).toBeTruthy();
  });
});

describe('invite: shown once, never kept', () => {
  it('create shows the code once, copies only the code and clears it when Done is pressed', async () => {
    const dialog = await createUser('n.haddad');
    expect(within(dialog).getByText(FAKE_CODE)).toBeTruthy();
    expect(within(dialog).getByText('n.haddad')).toBeTruthy();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Copy code' }));
    expect(clipboard.writeText).toHaveBeenCalledExactlyOnceWith(FAKE_CODE);
    expect(await within(dialog).findByRole('button', { name: 'Copied' })).toBeTruthy();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Done' }));
    await waitFor(() => { expect(document.body.textContent).not.toContain(FAKE_CODE); });
    expect(screen.queryByText(/not copied/)).toBeNull();
    expect(within(await table()).getByText('n.haddad')).toBeTruthy();
  });

  it('puts Copy first in the dialog so it takes focus, and only Done closes it', async () => {
    const dialog = await createUser('n.haddad');
    expect(within(dialog).getAllByRole('button')[0]?.textContent).toBe('Copy code');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.getByRole('dialog', { name: 'Invite for n.haddad' }).hasAttribute('open')).toBe(true);
    expect(within(dialog).getByText(FAKE_CODE)).toBeTruthy();
  });

  it('warns when Done is pressed before the code was copied', async () => {
    const dialog = await createUser('n.haddad');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Done' }));
    expect(await screen.findByText('The invite code was not copied.')).toBeTruthy();
    expect(document.body.textContent).not.toContain(FAKE_CODE);
  });

  it('says so when the clipboard is blocked, and does not claim Copied', async () => {
    clipboard.writeText = vi.fn().mockRejectedValue(new Error('blocked'));
    const dialog = await createUser('n.haddad');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Copy code' }));
    expect(await within(dialog).findByText(messages.invite.copyFailed)).toBeTruthy();
    expect(within(dialog).queryByRole('button', { name: 'Copied' })).toBeNull();
  });

  it('is gone from the page, the caches, storage and the URL after unmount', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    window.history.replaceState(null, '', '/users');
    const view = render(<App queryClient={client} createSource={() => idleSource} />);
    await userEvent.click(await screen.findByRole('button', { name: 'Add supervisor' }));
    await userEvent.type(within(await dialogEl()).getByLabelText('Username'), 'n.haddad');
    await userEvent.click(within(await dialogEl()).getByRole('button', { name: 'Create user' }));
    await screen.findByText(FAKE_CODE);
    const caches = () => JSON.stringify([client.getQueryCache().getAll().map((q) => q.state.data), client.getMutationCache().getAll().map((m) => [m.state.data, m.state.variables])]);
    expect(caches()).not.toContain('ABCD');
    expect(window.location.href).not.toContain('ABCD');
    expect(JSON.stringify([window.localStorage, window.sessionStorage])).not.toContain('ABCD');
    view.unmount();
    expect(document.body.textContent).not.toContain(FAKE_CODE);
  });

  it('is gone when the person leaves the page', async () => {
    const dialog = await createUser('n.haddad');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Copy code' }));
    window.history.pushState(null, '', '/flows');
    window.dispatchEvent(new PopStateEvent('popstate'));
    await waitFor(() => { expect(document.body.textContent).not.toContain(FAKE_CODE); });
  });

  it('never writes the code to the console', async () => {
    const spies = (['log', 'info', 'warn', 'error', 'debug'] as const).map((level) => vi.spyOn(console, level).mockImplementation(() => undefined));
    const dialog = await createUser('n.haddad');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Copy code' }));
    await userEvent.click(within(dialog).getByRole('button', { name: 'Done' }));
    for (const spy of spies) expect(JSON.stringify(spy.mock.calls)).not.toContain('ABCD');
  });

  it('reset password: confirms first, then shows a new code; a new invite needs no confirm', async () => {
    renderApp('/users');
    await userEvent.click(within(await rowOf('a.khan')).getByRole('button', { name: 'Reset password for a.khan' }));
    const confirm = await dialogEl();
    expect(within(confirm).getByText(/Their current password stops working/)).toBeTruthy();
    await userEvent.click(within(confirm).getByRole('button', { name: 'Reset password for a.khan' }));
    const result = await screen.findByRole('dialog', { name: 'Invite for a.khan' });
    expect(within(result).getByText(FAKE_CODE)).toBeTruthy();
    await userEvent.click(within(result).getByRole('button', { name: 'Done' }));
    await userEvent.click(within(await rowOf('j.okafor')).getByRole('button', { name: 'Send a new invite to j.okafor' }));
    expect(await screen.findByRole('dialog', { name: 'Invite for j.okafor' })).toBeTruthy();
  });
});

describe('actions', () => {
  it('add user: name taken stays on the field and keeps the dialog open', async () => {
    renderApp('/users');
    await userEvent.click(await screen.findByRole('button', { name: 'Add supervisor' }));
    const dialog = await dialogEl();
    expect(within(dialog).getByText('They will be a supervisor.')).toBeTruthy();
    await userEvent.type(within(dialog).getByLabelText('Username'), 'marta.l');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create user' }));
    expect(await within(dialog).findByText(messages.problem.nameTaken)).toBeTruthy();
    expect(within(dialog).getByLabelText('Username').getAttribute('aria-invalid')).toBe('true');
  });

  it('add user: bad name is explained, and the extra lower role is sent', async () => {
    const sent: string[] = [];
    setTransport((req) => { if (req.method === 'POST' && req.url === '/api/users') sent.push(req.body ?? ''); return base(req); });
    renderApp('/users');
    await userEvent.click(await screen.findByRole('button', { name: 'Add supervisor' }));
    const dialog = await dialogEl();
    await userEvent.type(within(dialog).getByLabelText('Username'), 'X');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create user' }));
    expect(await within(dialog).findByText(messages.problem.invalidName)).toBeTruthy();
    await userEvent.clear(within(dialog).getByLabelText('Username'));
    await userEvent.type(within(dialog).getByLabelText('Username'), 'n.haddad');
    await userEvent.click(within(dialog).getByRole('checkbox', { name: 'Agent' }));
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create user' }));
    await screen.findByRole('dialog', { name: 'Invite for n.haddad' });
    expect(JSON.parse(sent.at(-1) ?? '{}')).toEqual({ name: 'n.haddad', roles: ['supervisor', 'agent'] });
  });

  it('supervisor adds an agent into their own team', async () => {
    setFixtureUser('supervisor');
    renderApp('/users');
    await userEvent.click(await screen.findByRole('button', { name: 'Add agent' }));
    const dialog = await dialogEl();
    expect(within(dialog).queryByRole('checkbox')).toBeNull();
    await userEvent.type(within(dialog).getByLabelText('Username'), 'z.new');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create user' }));
    await screen.findByRole('dialog', { name: 'Invite for z.new' });
    expect(within(await rowOf('z.new')).getByText('North')).toBeTruthy();
  });

  it('disable: plain confirm names the person, then the row shows Disabled and Enable', async () => {
    renderApp('/users');
    await userEvent.click(within(await rowOf('a.khan')).getByRole('button', { name: 'Disable a.khan' }));
    const dialog = await dialogEl();
    expect(within(dialog).queryByRole('textbox')).toBeNull();
    expect(within(dialog).getByText(/a\.khan \(agt-0007\) cannot sign in/)).toBeTruthy();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Disable a.khan' }));
    expect(await screen.findByText('a.khan is disabled.')).toBeTruthy();
    await waitFor(() => { expect(within(rowNow('a.khan')).getByText('Disabled')).toBeTruthy(); });
  });

  it('enable needs no confirm and toasts after the server answers', async () => {
    renderApp('/users');
    await userEvent.click(within(await rowOf('r.silva')).getByRole('button', { name: 'Enable r.silva' }));
    expect(await screen.findByText('r.silva can sign in again.')).toBeTruthy();
    await waitFor(() => { expect(buttonsIn(rowNow('r.silva'))).toContain('Disable r.silva'); });
  });

  it('change roles: the main role is fixed, lower roles toggle, and an agent has no Change roles', async () => {
    renderApp('/users');
    expect(buttonsIn(await rowOf('a.khan')).join()).not.toContain('Change roles');
    await userEvent.click(within(await rowOf('j.okafor')).getByRole('button', { name: 'Change roles of j.okafor' }));
    const dialog = await dialogEl();
    const main = within(dialog).getByRole('checkbox', { name: 'Supervisor (main role)' });
    expect((main as HTMLInputElement).checked).toBe(true);
    expect((main as HTMLInputElement).disabled).toBe(true);
    await userEvent.click(within(dialog).getByRole('checkbox', { name: 'Agent' }));
    await userEvent.click(within(dialog).getByRole('button', { name: /^Save roles for/ }));
    expect(await screen.findByText('Roles saved for j.okafor.')).toBeTruthy();
    await waitFor(() => { expect(within(rowNow('j.okafor')).queryByText('Supervisor')).toBeTruthy(); });
  });

  it('assign team moves a person; teams can be created and a duplicate is refused on the field', async () => {
    renderApp('/users');
    await userEvent.click(within(await rowOf('a.khan')).getByRole('button', { name: 'Assign a team to a.khan' }));
    const dialog = await dialogEl();
    await userEvent.selectOptions(await within(dialog).findByRole('combobox', { name: 'Team' }), 'South');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Move a.khan' }));
    expect(await screen.findByText('a.khan is in South.')).toBeTruthy();
    await waitFor(() => { expect(within(rowNow('a.khan')).getByText('South')).toBeTruthy(); });
    await userEvent.click(screen.getByRole('button', { name: 'Teams' }));
    const teams = await dialogEl();
    await userEvent.type(within(teams).getByLabelText('New team name'), 'East');
    await userEvent.click(within(teams).getByRole('button', { name: 'Create team' }));
    expect(await screen.findByText('Team East created.')).toBeTruthy();
    await userEvent.type(within(teams).getByLabelText('New team name'), 'East');
    await userEvent.click(within(teams).getByRole('button', { name: 'Create team' }));
    expect(await within(teams).findByText(messages.problem.nameTaken)).toBeTruthy();
  });
});

describe('mapped errors', () => {
  const disable = async () => {
    renderApp('/users');
    await userEvent.click(within(await rowOf('a.khan')).getByRole('button', { name: 'Disable a.khan' }));
    const dialog = await dialogEl();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Disable a.khan' }));
    return dialog;
  };
  it.each([
    [409, 'last_superuser', messages.problem.lastSuperuser],
    [409, 'cannot_disable_self', messages.problem.cannotDisableSelf],
    [429, 'rate_limited', messages.problem.rateLimited],
    [403, 'forbidden', messages.problem.cannot],
    [404, 'not_found', messages.problem.notFound],
  ])('disable %i %s shows plain words and the reference, and keeps the dialog', async (status, code, sentence) => {
    setTransport(failing('POST', /disable/, status, code));
    const dialog = await disable();
    expect(await within(dialog).findByText(sentence)).toBeTruthy();
    expect(within(dialog).getByText('e-9')).toBeTruthy();
    expect(dialog.textContent).not.toContain('server words');
  });

  it('a network error says nothing was changed', async () => {
    setTransport((req) => (req.method === 'POST' ? Promise.reject(new TypeError('offline')) : base(req)));
    const dialog = await disable();
    expect(await within(dialog).findByText(messages.problem.network)).toBeTruthy();
  });

  it('enable refused for a demo account toasts the demo_posture sentence', async () => {
    setTransport(failing('POST', /enable/, 409, 'demo_posture'));
    renderApp('/users');
    await userEvent.click(within(await rowOf('r.silva')).getByRole('button', { name: 'Enable r.silva' }));
    expect(await screen.findByText(new RegExp(messages.problem.demoPosture))).toBeTruthy();
  });

  it('maps every code in problemFor', () => {
    expect(problemFor('create', { code: 'name_taken' }).kind).toBe('nameTaken');
    expect(problemFor('create', { code: 'invalid_name' }).body).toBe(messages.problem.invalidName);
    expect(problemFor('teamCreate', { code: 'invalid_name' }).body).toBe(messages.problem.invalidTeamName);
    expect(problemFor('enable', { status: 500 }).body).toBe(messages.problem.other);
    expect(problemFor('roles', { status: 403, code: 'forbidden' }).title).toBe('Roles not changed.');
  });

  it('has no em dash in any string', () => {
    expect(JSON.stringify(messages)).not.toContain('—');
  });
});

describe('detail and keyboard', () => {
  it('opens a person from the row with Enter, and arrow keys move between rows', async () => {
    renderApp('/users');
    const first = (await table()).querySelectorAll('tbody tr')[0] as HTMLElement;
    first.focus();
    await userEvent.keyboard('{ArrowDown}');
    expect(document.activeElement).toBe((await table()).querySelectorAll('tbody tr')[1]);
    await userEvent.keyboard('{Enter}');
    await waitFor(() => { expect(window.location.pathname).toMatch(/^\/users\/[a-z]+-\d+$/); });
  });

  it('shows the person at /users/:uid with the same actions', async () => {
    renderApp('/users/sup-0001');
    expect(await screen.findByRole('heading', { level: 1, name: 'marta.l' })).toBeTruthy();
    expect(screen.getByText('sup-0001')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Disable marta.l' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Back to Users' })).toBeTruthy();
  });

  it('says not found for a person the viewer cannot see', async () => {
    setFixtureUser('supervisor');
    renderApp('/users/agt-0010');
    expect(await screen.findByText('This person was not found')).toBeTruthy();
  });

  it('keeps hierarchy on the detail page: no buttons for someone you do not manage', async () => {
    renderApp('/users/adm-0001');
    await screen.findByRole('heading', { level: 1, name: 'priya.raman' });
    expect(screen.queryByRole('button', { name: /priya\.raman/ })).toBeNull();
  });

  it('leaves the signed-out agent on the not-available page without loading users', async () => {
    setFixtureUser('agent');
    const seen: string[] = [];
    setTransport((req) => { seen.push(req.url); return base(req); });
    renderApp('/users');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(seen).not.toContain('/api/users');
  });
});
