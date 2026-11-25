import type { QueryClient } from '@tanstack/react-query';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport, type TransportRequest } from '@/api';
import { setFixtureUser, type FixtureUserKey } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp, testQueryClient } from '@/test/helpers';
import { customersLayer, resetCustomerFixtures } from './fixtureApi';

const posts: { url: string; body: Record<string, unknown> }[] = [];
const useFixtures = () => {
  setTransport(async (r: TransportRequest) => {
    if (r.method === 'POST' && r.url.startsWith('/api/customers/')) posts.push({ url: r.url, body: JSON.parse(r.body ?? '{}') as Record<string, unknown> });
    return (await customersLayer(r)) ?? fixtureTransport(r);
  });
};
const off = (el: HTMLElement) => el.getAttribute('aria-disabled') === 'true' || el.hasAttribute('disabled');
const open = (qc: QueryClient = testQueryClient()) => renderApp('/customers/locks', { queryClient: qc });
const check = async (id: string) => {
  await userEvent.type(await screen.findByLabelText('Customer ID'), id);
  await userEvent.click(screen.getByRole('button', { name: 'Check' }));
};
const rowOf = (name: string) => screen.getByText(name).closest('li') as HTMLElement;
const startUnlock = async (which: 'Keypad PIN' | 'Date of birth') => {
  await userEvent.click(within(rowOf(which)).getByRole('button', { name: 'Unlock' }));
  return screen.findByRole('dialog');
};
const confirmWith = async (again: string) => {
  const dlg = screen.getByRole('dialog');
  await userEvent.type(within(dlg).getByLabelText('Type the customer ID again'), again);
  await userEvent.click(within(dlg).getByRole('button', { name: 'Unlock' }));
};
beforeEach(() => { posts.length = 0; resetCustomerFixtures(); useFixtures(); setFixtureUser('supervisor'); });

describe('Customer locks: access', () => {
  it('shows the nav item to a supervisor only', async () => {  // mutant: nav entry for every role
    const seen: Record<string, boolean> = {};
    for (const role of ['supervisor', 'admin', 'agent', 'superuser'] as FixtureUserKey[]) {
      setFixtureUser(role);
      const a = open();
      await waitFor(() => { expect(document.querySelector('nav')).toBeTruthy(); });
      seen[role] = screen.queryAllByRole('link', { name: 'Customer locks' }).length > 0;
      a.unmount();
    }
    expect(seen).toEqual({ supervisor: true, admin: false, agent: false, superuser: false });
  });

  it('shows the forbidden notice to a role without the permission', async () => {
    setFixtureUser('admin');
    open();
    expect(await screen.findByText(/needs a supervisor/)).toBeTruthy();
    expect(screen.queryByLabelText('Customer ID')).toBeNull();
  });
});

describe('Customer locks: check', () => {
  it('shows the title, lead, field with hint and a Check button that waits for a valid id', async () => {  // mutant: button always enabled
    open();
    expect(await screen.findByRole('heading', { level: 1, name: 'Customer locks' })).toBeTruthy();
    expect(screen.getByText("Check a customer's keypad PIN and date of birth locks, and lift one after you have confirmed who they are.")).toBeTruthy();
    expect(screen.getByText('Like C1234')).toBeTruthy();
    const b = screen.getByRole('button', { name: 'Check' });
    expect(off(b)).toBe(true);
    await userEvent.type(screen.getByLabelText('Customer ID'), 'C48');
    expect(off(b)).toBe(true);
    await userEvent.type(screen.getByLabelText('Customer ID'), '21');
    expect(off(b)).toBe(false);
  });

  it('shows both pills, the tail only, and the same-shape sentence; the id goes in the body, never the URL', async () => {  // mutant: id in the URL; full id echoed
    open();
    await check('C4821');
    expect(await screen.findByText('C**21')).toBeTruthy();
    expect(within(rowOf('Keypad PIN')).getByText('Locked')).toBeTruthy();
    expect(within(rowOf('Date of birth')).getByText('Not locked')).toBeTruthy();
    expect(screen.getByText('An ID we do not know looks the same as an ID that is not locked.')).toBeTruthy();
    expect(posts).toEqual([{ url: '/api/customers/locks', body: { customer_id: 'C4821' } }]);
    expect(document.body.textContent).not.toContain('C4821');
  });

  it('answers an unknown id and a known id with both locks off with the same screen', async () => {  // mutant: unknown id told apart
    const a = open();
    await check('C1234'); // a KNOWN customer with both locks off
    await screen.findByText('C**34');
    const first = document.querySelector('main')?.textContent ?? '';
    a.unmount();
    open();
    await check('C7777');
    await screen.findByText('C**77');
    expect((document.querySelector('main')?.textContent ?? '').replace('C**77', 'C**34')).toBe(first);
  });

  it('keeps Unlock focusable but off, with the reason, on a lock that is off', async () => {  // mutant: Unlock enabled on an off lock
    open();
    await check('C4821');
    await screen.findByText('C**21');
    const b = within(rowOf('Date of birth')).getByRole('button', { name: 'Unlock' });
    expect(off(b)).toBe(true);
    expect(b.hasAttribute('disabled')).toBe(false);
    expect(within(rowOf('Date of birth')).getByText('This lock is off. There is nothing to unlock.')).toBeTruthy();
    expect(off(within(rowOf('Keypad PIN')).getByRole('button', { name: 'Unlock' }))).toBe(false);
  });

  it('drops the result when the id is edited, so an old answer is never read for a new id', async () => {  // mutant: stale result kept
    open();
    await check('C4821');
    await screen.findByText('C**21');
    await userEvent.type(screen.getByLabelText('Customer ID'), '{backspace}');
    expect(screen.queryByText('C**21')).toBeNull();
    expect(screen.queryByText('Keypad PIN')).toBeNull();
  });

  it('shows a rate-limited check as a warning with the server text, and the id is not in it', async () => {
    open();
    await check('C9001');
    expect(await screen.findByText('Too many checks for now.')).toBeTruthy();
    expect(screen.getByText('Too many lock checks. Try again in a minute.')).toBeTruthy();
    expect(screen.getByRole('status').textContent).not.toContain('C9001');
  });

  it('shows a down and a not-configured service as errors with their own text', async () => {
    const a = open();
    await check('C9002');
    expect(await screen.findByText('The lock status could not be checked.')).toBeTruthy();
    expect(screen.getByText('The lock service is not available right now. Nothing was confirmed.')).toBeTruthy();
    a.unmount();
    open();
    await check('C9003');
    expect(await screen.findByText('Customer locks are not configured on this server.')).toBeTruthy();
  });

  it('shows a loading state while the check runs', async () => {
    open();
    await check('C9008');
    expect(await screen.findByText('Checking the locks')).toBeTruthy();
  });

  it('puts nothing in the query cache and nothing in the mutation variables', async () => {  // mutant: useQuery keyed by the id
    const qc = testQueryClient();
    open(qc);
    await check('C4823');
    await screen.findByText('C**23');
    await startUnlock('Keypad PIN');
    await confirmWith('C4823');
    await screen.findByText('Unlocked.');
    const dump = JSON.stringify([qc.getQueryCache().getAll().map((q) => [q.queryKey, q.state.data]), qc.getMutationCache().getAll().map((m) => [m.options.mutationKey, m.state.variables, m.state.data])]);
    expect(dump).not.toContain('C4823');
    expect(JSON.stringify(Object.entries(window.localStorage)) + JSON.stringify(Object.entries(window.sessionStorage))).not.toContain('C4823');
    expect(window.location.href).not.toContain('C4823');
  });

  it('starts empty after leaving and coming back', async () => {  // mutant: id kept outside the component
    const a = open();
    await userEvent.type(await screen.findByLabelText('Customer ID'), 'C4821');
    a.unmount();
    open();
    expect((await screen.findByLabelText<HTMLInputElement>('Customer ID')).value).toBe('');
  });
});

describe('Customer locks: unlock', () => {
  it('needs the id typed again, sends both ids and confirm, then shows the banner and turns the pill', async () => {  // mutant: no typed confirm
    open();
    await check('C4821');
    await screen.findByText('C**21');
    const dlg = await startUnlock('Keypad PIN');
    expect(within(dlg).getByRole('heading', { name: 'Unlock keypad PIN for C**21?' })).toBeTruthy();
    expect(within(dlg).getByText('The customer can try again at once. This is recorded in the audit log.')).toBeTruthy();
    const go = within(dlg).getByRole('button', { name: 'Unlock' });
    await userEvent.click(go);
    expect(posts.filter((p) => p.url === '/api/customers/unlock')).toEqual([]);
    await userEvent.type(within(dlg).getByLabelText('Type the customer ID again'), 'C4821');
    await userEvent.click(go);
    expect(await screen.findByText('Unlocked.')).toBeTruthy();
    expect(posts.at(-1)).toEqual({ url: '/api/customers/unlock', body: { customer_id: 'C4821', kind: 'pin', confirm: true, confirm_customer_id: 'C4821' } });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByText('Keypad PIN')).toBeNull(); // the result is dropped: the next step is a fresh Check
    expect(screen.getByLabelText<HTMLInputElement>('Customer ID').value).toBe(''); // mutant: id kept after success
    expect(document.body.textContent).not.toContain('C4821');
  });

  it('unlocks the date of birth with kind dob', async () => {  // mutant: kind fixed to pin
    open();
    await check('C4823');
    await screen.findByText('C**23');
    await startUnlock('Date of birth');
    await confirmWith('C4823');
    await screen.findByText('Unlocked.');
    expect(posts.at(-1)?.body).toMatchObject({ kind: 'dob' });
  });

  it('keeps Unlock off while the second entry differs, and sends nothing', async () => {  // mutant: typed id not compared
    open();
    await check('C4821');
    await screen.findByText('C**21');
    const dlg = await startUnlock('Keypad PIN');
    await userEvent.type(within(dlg).getByLabelText('Type the customer ID again'), 'C4822');
    const go = within(dlg).getByRole('button', { name: 'Unlock' });
    await userEvent.click(go);
    expect(off(go)).toBe(true);
    expect(posts.filter((p) => p.url === '/api/customers/unlock')).toEqual([]);
  });

  it('sends one request on a double click of the confirm button', async () => {  // mutant: no synchronous guard
    open();
    await check('C4821');
    await screen.findByText('C**21');
    const dlg = await startUnlock('Keypad PIN');
    await userEvent.type(within(dlg).getByLabelText('Type the customer ID again'), 'C4821');
    const go = within(dlg).getByRole('button', { name: 'Unlock' });
    act(() => { go.click(); go.click(); });
    await screen.findByText('Unlocked.');
    expect(posts.filter((p) => p.url === '/api/customers/unlock')).toHaveLength(1);
  });

  it('says nothing changed when the lock was already off', async () => {  // mutant: shown as unlocked
    open();
    await check('C9005');
    await screen.findByText('C**05');
    await startUnlock('Keypad PIN');
    await confirmWith('C9005');
    expect(await screen.findByText('It was not locked.')).toBeTruthy();
    expect(screen.getByText('Nothing changed.')).toBeTruthy();
    expect(screen.queryByText('Unlocked.')).toBeNull();
    expect(within(rowOf('Keypad PIN')).getByText('Not locked')).toBeTruthy(); // the server said so: shown, id kept
  });

  it('keeps the dialog open with the server text when the service is down, with no id in it', async () => {  // mutant: failure shown as success; dialog closed
    open();
    await check('C9007');
    await screen.findByText('C**07');
    await startUnlock('Keypad PIN');
    await confirmWith('C9007');
    expect(await screen.findByText('The unlock was not confirmed.')).toBeTruthy();
    expect(screen.getByText('The lock service is not available right now. Nothing was confirmed.')).toBeTruthy();
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(screen.queryByText('Unlocked.')).toBeNull();
    expect(within(rowOf('Keypad PIN')).getByText('Locked')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).not.toContain('C9007');
  });

  it('tells the supervisor to check the status again when the outcome is unknown', async () => {  // mutant: unknown outcome shown as plain failure
    open();
    await check('C9004');
    await screen.findByText('C**04');
    await startUnlock('Keypad PIN');
    await confirmWith('C9004');
    expect(await screen.findByText('The unlock result is not known.')).toBeTruthy();
    expect(screen.getByText('Check the status again before trying again.')).toBeTruthy();
    expect(screen.getAllByText('e-7f31c2').length).toBeGreaterThan(0); // the support reference stays
    expect(screen.queryByRole('dialog')).toBeNull(); // mutant: dialog left open with a live Unlock
    expect(screen.queryByText('Keypad PIN')).toBeNull(); // mutant: row still says Locked as fact
    await userEvent.click(screen.getByRole('button', { name: 'Check' }));
    expect(await screen.findByText('Keypad PIN')).toBeTruthy();
    expect(screen.queryByText('The unlock result is not known.')).toBeNull();
  });

  it('shows a rate-limited unlock under the dialog and leaves the lock as it was', async () => {
    open();
    await check('C9006');
    await screen.findByText('C**06');
    await startUnlock('Keypad PIN');
    await confirmWith('C9006');
    expect(await screen.findByText('Too many unlocks for now.')).toBeTruthy();
    expect(screen.getByText('Too many unlocks. Try again in a minute.')).toBeTruthy();
    expect(within(rowOf('Keypad PIN')).getByText('Locked')).toBeTruthy();
  });

  it('clears the second entry on Cancel and on Escape, so the dialog opens empty again', async () => {  // mutant: typed id kept
    open();
    await check('C4821');
    await screen.findByText('C**21');
    const first = await startUnlock('Keypad PIN');
    await userEvent.type(within(first).getByLabelText('Type the customer ID again'), 'C48');
    await userEvent.click(within(first).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    const second = await startUnlock('Keypad PIN');
    expect(within(second).getByLabelText<HTMLInputElement>('Type the customer ID again').value).toBe('');
    await userEvent.type(within(second).getByLabelText('Type the customer ID again'), 'C4');
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    const third = await startUnlock('Keypad PIN');
    expect(within(third).getByLabelText<HTMLInputElement>('Type the customer ID again').value).toBe('');
  });

  it('returns focus to the Unlock button that opened the dialog', async () => {
    open();
    await check('C4821');
    await screen.findByText('C**21');
    const b = within(rowOf('Keypad PIN')).getByRole('button', { name: 'Unlock' });
    await userEvent.click(b);
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Cancel' }));
    expect(document.activeElement).toBe(b);
  });

  it('shows the footer about the 24 hour end of a PIN lock', async () => {
    open();
    expect(await screen.findByText('A PIN lock also ends on its own 24 hours after the last wrong PIN.')).toBeTruthy();
  });

  it('never renders server text as markup', async () => {  // mutant: message rendered as markup
    setTransport((r) => r.url === '/api/customers/locks'
      ? Promise.resolve(new Response(JSON.stringify({ error: { code: 'dependency_down', message: '<img src=x onerror=alert(1)>', ref: 'e-1' } }), { status: 503 }))
      : fixtureTransport(r));
    open();
    await check('C4821');
    await screen.findByText('The lock status could not be checked.');
    expect(document.querySelector('img')).toBeNull();
  });

  it('focuses the id field when the page opens', async () => {  // mutant: focus left on body
    open();
    const f = await screen.findByLabelText('Customer ID');
    await waitFor(() => { expect(document.activeElement).toBe(f); });
  });

  it('submits from the Enter key in the dialog only when the typed id matches', async () => {  // mutant: Enter submits a mismatch
    open();
    await check('C4821');
    await screen.findByText('C**21');
    const dlg = await startUnlock('Keypad PIN');
    const again = within(dlg).getByLabelText('Type the customer ID again');
    await userEvent.type(again, 'C4822{Enter}');
    expect(posts.filter((p) => p.url === '/api/customers/unlock')).toEqual([]);
    await userEvent.clear(again);
    await userEvent.type(again, 'C4821{Enter}');
    expect(await screen.findByText('Unlocked.')).toBeTruthy();
  });
});

describe('Customer locks: leaving a dialog while the unlock is in flight', () => {
  let release: () => void = () => undefined;
  const hold = () => {
    const gate = new Promise<void>((resolve) => { release = resolve; });
    setTransport(async (r) => {
      if (r.url === '/api/customers/unlock') { posts.push({ url: r.url, body: JSON.parse(r.body ?? '{}') as Record<string, unknown> }); await gate; }
      return (await customersLayer(r)) ?? fixtureTransport(r);
    });
  };
  const inFlight = async () => {
    hold();
    open();
    await check('C4823');
    await screen.findByText('C**23');
    await startUnlock('Keypad PIN');
    await confirmWith('C4823');
    await waitFor(() => { expect(posts.filter((p) => p.url === '/api/customers/unlock')).toHaveLength(1); });
  };

  it('keeps the dialog open on Escape, says it is working, and ends with the banner; a second unlock then works', async () => {  // mutant: Escape resets the mutation and leaves the page stuck
    await inFlight();
    await userEvent.keyboard('{Escape}');
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(screen.getByText('Unlocking. Please wait.')).toBeTruthy();
    release();
    expect(await screen.findByText('Unlocked.')).toBeTruthy();
    expect(screen.queryByRole('dialog')).toBeNull();
    await check('C4823');
    await screen.findByText('Keypad PIN');
    await startUnlock('Date of birth');
    await confirmWith('C4823');
    await waitFor(() => { expect(posts.filter((p) => p.url === '/api/customers/unlock')).toHaveLength(2); });
  });

  it('ignores an Escape that lands in the same tick as the click, before the busy state renders', async () => {  // mutant: guard reads rendered isPending, not the ref
    hold();
    open();
    await check('C4823');
    await screen.findByText('C**23');
    const dlg = await startUnlock('Keypad PIN');
    await userEvent.type(within(dlg).getByLabelText('Type the customer ID again'), 'C4823');
    const go = within(dlg).getByRole('button', { name: 'Unlock' });
    act(() => { go.click(); fireEvent.keyDown(dlg, { key: 'Escape' }); });
    expect(screen.getByRole('dialog')).toBeTruthy();
    release();
    expect(await screen.findByText('Unlocked.')).toBeTruthy();
  });

  it('ignores Cancel while the request runs', async () => {
    await inFlight();
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }));
    expect(screen.getByRole('dialog')).toBeTruthy();
    release();
    expect(await screen.findByText('Unlocked.')).toBeTruthy();
  });
});
