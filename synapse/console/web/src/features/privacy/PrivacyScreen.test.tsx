import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport, type TransportRequest } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';

const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } }));
let posts: unknown[] = [];
const serve = (post: () => Promise<Response>, summary: () => Promise<Response> = () => json({ enrolled: 3, opted_out: 2, erased: 1 })) => {
  posts = [];
  setTransport(async (r: TransportRequest) => {
    if (r.url === '/api/admin/erasure/summary') return summary();
    if (r.url === '/api/admin/erasure') { posts.push(r.body); return post(); }
    const res = await fixtureTransport(r);
    if (r.url !== '/api/me') return res;
    const me = (await res.json()) as { permissions: string[]; nav: unknown[] };
    return json({ ...me, permissions: [...me.permissions, 'erasure.run'], nav: [...me.nav, { id: 'privacy', label: 'Privacy', group: 'People', path: '/admin/privacy', icon: 'list' }] });
  });
};
const off = (el: HTMLElement) => el.getAttribute('aria-disabled') === 'true' || el.hasAttribute('disabled');
const open = () => renderApp('/admin/privacy');
const ask = async (id = 'C4821') => {
  await userEvent.type(await screen.findByLabelText('Customer id'), id);
  await userEvent.click(screen.getByRole('button', { name: 'Erase customer' }));
};
beforeEach(() => { setTransport(fixtureTransport); setFixtureUser('admin'); });

describe('privacy page', () => {
  it('warns, shows counts, and keeps Erase disabled until the id looks right', async () => {  // mutant: button always enabled
    serve(() => json({}));
    open();
    expect(await screen.findByText('This cannot be undone.')).toBeTruthy();
    expect(await screen.findByText('Enrolled')).toBeTruthy();
    const b = screen.getByRole('button', { name: 'Erase customer' });
    expect(off(b)).toBe(true);
    await userEvent.type(screen.getByLabelText('Customer id'), 'C48');
    expect(off(b)).toBe(true);
  });

  it('needs the id typed again, sends both, shows the masked result and clears the id', async () => {  // mutant: no typed confirm; id echoed
    serve(() => json({ done: true, remaining: [], customer: 'C**21' }));
    open();
    await ask();
    const dlg = await screen.findByRole('dialog');
    const go = within(dlg).getByRole('button', { name: 'Erase for good' });
    await userEvent.click(go);
    expect(posts).toEqual([]);
    await userEvent.type(within(dlg).getByLabelText('Type the customer id again'), 'C4821');
    await userEvent.click(go);
    expect(await screen.findByText('Customer C**21 is erased.')).toBeTruthy();
    expect(JSON.parse(posts[0] as string)).toEqual({ customer_id: 'C4821', confirm: true, confirm_customer_id: 'C4821' });
    expect(document.body.textContent).not.toContain('C4821');
    expect(screen.getByLabelText<HTMLInputElement>('Customer id').value).toBe('');
  });

  it('shows what is left after a partial erase', async () => {  // mutant: partial shown as done
    serve(() => json({ done: false, remaining: ['voiceprint'], customer: 'C**21' }));
    open();
    await ask();
    await userEvent.type(within(await screen.findByRole('dialog')).getByLabelText('Type the customer id again'), 'C4821');
    await userEvent.click(screen.getByRole('button', { name: 'Erase for good' }));
    expect(await screen.findByText('Only partly erased.')).toBeTruthy();
    expect(screen.getByText(/still to do: voiceprint/)).toBeTruthy();
  });

  it('keeps the dialog open with a clean error when the server fails', async () => {  // mutant: failure shown as success
    serve(() => json({ error: { code: 'dependency_down', message: 'The erasure service is not available right now. Nothing was confirmed.', ref: 'e-9' } }, 503));
    open();
    await ask();
    await userEvent.type(within(await screen.findByRole('dialog')).getByLabelText('Type the customer id again'), 'C4821');
    await userEvent.click(screen.getByRole('button', { name: 'Erase for good' }));
    expect(await screen.findByText('The customer was not confirmed erased.')).toBeTruthy();
    expect(screen.queryByText('Erased.')).toBeNull();
    expect(screen.getByRole('dialog')).toBeTruthy();
  });

  it('keeps Erase for good off while the second entry differs, and sends nothing', async () => {  // mutant: typed id not compared
    serve(() => json({ done: true, remaining: [], customer: 'C**21' }));
    open();
    await ask();
    const dlg = await screen.findByRole('dialog');
    const go = within(dlg).getByRole('button', { name: 'Erase for good' });
    await userEvent.type(within(dlg).getByLabelText('Type the customer id again'), 'C4822');
    await userEvent.click(go);
    expect(off(go)).toBe(true);
    expect(posts).toEqual([]);
  });

  it('does not let the operator start while the counts are missing', async () => {  // mutant: preview step skipped
    serve(() => json({}), () => json({ error: { code: 'x', message: 'x' } }, 503));
    open();
    await waitFor(() => { expect(screen.getByText('The counts are not available')).toBeTruthy(); });
    await userEvent.type(screen.getByLabelText('Customer id'), 'C4821');
    expect(off(screen.getByRole('button', { name: 'Erase customer' }))).toBe(true);
  });

  it('never renders server-sent text as markup', async () => {  // mutant: message rendered as markup
    serve(() => json({ error: { code: 'dependency_down', message: '<img src=x onerror=alert(1)>', ref: 'e-1' } }, 503));
    open();
    await ask();
    await userEvent.type(within(await screen.findByRole('dialog')).getByLabelText('Type the customer id again'), 'C4821');
    await userEvent.click(screen.getByRole('button', { name: 'Erase for good' }));
    await screen.findByText('The customer was not confirmed erased.');
    expect(document.querySelector('img')).toBeNull();
  });

  it('shows the forbidden notice on a 403 and an error state when the counts fail', async () => {
    serve(() => json({}), () => json({ error: { code: 'forbidden', message: 'x' } }, 403));
    const a = open();
    expect(await screen.findByText(/needs an administrator or a superuser/)).toBeTruthy();
    a.unmount();
    serve(() => json({}), () => json({ error: { code: 'x', message: 'x' } }, 503));
    open();
    await waitFor(() => { expect(screen.getByText('The counts are not available')).toBeTruthy(); });
  });
});
