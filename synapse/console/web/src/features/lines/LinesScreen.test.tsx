import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { endpoints, request, setTransport, type Scenario } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { pickOption } from '@/test/pick';

const scenarioFor = (path: RegExp, scenario: Scenario) => { setTransport((req) => fixtureTransport(path.test(req.url) ? { ...req, scenario } : req)); };
const rowOf = async (name: string) => {
  const row = within(await screen.findByRole('table', { name: 'Phone numbers list' })).getAllByRole('row').find((r) => within(r).queryByText(name));
  if (!row) throw new Error(`no row for ${name}`);
  return row;
};
const change = async (name: string) => { await userEvent.click(within(await rowOf(name)).getByRole('button', { name: `Change the version that ${name} runs` })); return screen.findByRole('dialog'); };

describe('phone numbers page', () => {
  it('lists each phone number with what it runs, in words', async () => {
    setFixtureUser('admin');
    renderApp('/lines');
    await screen.findByRole('heading', { level: 1, name: 'Phone numbers' });
    const main = within(await rowOf('Main line'));
    expect(main.getByText('card-lost v2')).toBeTruthy();
    expect(main.getByText('Callers')).toBeTruthy();
    expect(within(await rowOf('Test line')).getByText('Test calls only')).toBeTruthy();
    expect(within(screen.getByRole('table', { name: 'Phone numbers list' })).queryByText(/live/i)).toBeNull();
  });

  it('also opens at /lines', async () => {
    setFixtureUser('admin');
    renderApp('/lines');
    expect(await screen.findByRole('heading', { level: 1, name: 'Phone numbers' })).toBeTruthy();
  });

  it('hides the change button from a supervisor, who can still read', async () => {
    setFixtureUser('supervisor');
    renderApp('/lines');
    await rowOf('Main line');
    expect(screen.queryByRole('button', { name: /Change the version/ })).toBeNull();
  });

  it('states exactly what changes, then binds and shows the new version', async () => {
    setFixtureUser('admin');
    renderApp('/lines');
    const dialog = await change('Main line');
    expect(within(dialog).getByText(/Main line runs card-lost v2 now/)).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: 'Switch to card-lost v2' }).getAttribute('aria-disabled')).toBe('true');
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Version' }), 'v003');
    expect(within(dialog).getByText(/Main line will run card-lost v3 instead of card-lost v2/)).toBeTruthy();
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Version' }), 'v001');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Roll back to card-lost v1' }));
    expect(await screen.findByText('Main line updated.')).toBeTruthy();
    await waitFor(() => { expect(within(screen.getByRole('table', { name: 'Phone numbers list' })).getByText('card-lost v1')).toBeTruthy(); });
  });

  it('sets a phone number with the same version, and shows it in the list', async () => {
    setFixtureUser('admin');
    renderApp('/lines');
    const dialog = await change('Main line');
    const field = within(dialog).getByRole<HTMLInputElement>('textbox', { name: 'Phone number' });
    expect(field.value).toBe('+1 555 0100');
    await userEvent.clear(field);
    await userEvent.type(field, '+15550100999');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save phone number' }));
    expect(await screen.findByText('Main line updated.')).toBeTruthy();
    await waitFor(() => { expect(within(screen.getByRole('table', { name: 'Phone numbers list' })).getByText('+15550100999')).toBeTruthy(); });
  });

  it('refuses a malformed number before sending, and an empty field removes the number', async () => {
    setFixtureUser('admin');
    renderApp('/lines');
    const dialog = await change('Main line');
    const field = within(dialog).getByRole<HTMLInputElement>('textbox', { name: 'Phone number' });
    await userEvent.clear(field);
    await userEvent.type(field, '555-abc');
    expect(within(dialog).getAllByText(/Use a plus sign and 7 to 15 digits/).length).toBeGreaterThan(0);
    expect(within(dialog).getByRole('button', { name: 'Save phone number' }).getAttribute('aria-disabled')).toBe('true');
    await userEvent.clear(field);
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save phone number' }));
    expect(await screen.findByText('Main line updated.')).toBeTruthy();
    expect(await within(await rowOf('Main line')).findByText('No number assigned')).toBeTruthy();
  });

  it('says a number is already on another line, in words', async () => {
    setFixtureUser('admin');
    renderApp('/lines');
    const dialog = await change('Main line');
    const field = within(dialog).getByRole('textbox', { name: 'Phone number' });
    await userEvent.clear(field);
    await userEvent.type(field, '+15550101');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save phone number' }));
    expect(await within(dialog).findByText(/already on another phone number line/)).toBeTruthy();
  });

  it('words an earlier version as a roll back', async () => {
    setFixtureUser('admin');
    renderApp('/lines');
    const dialog = await change('Main line');
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Version' }), 'v001');
    expect(within(dialog).getByText(/earlier version of the same flow/)).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: 'Roll back to card-lost v1' })).toBeTruthy();
  });

  it('keeps the dialog on stale_binding, refreshes what it shows and says nothing changed', async () => {
    setFixtureUser('admin');
    renderApp('/lines');
    const dialog = await change('Main line');
    await request(endpoints.bindLine, { params: { id: 'main' }, body: { flow: 'card-lost', version: 'v001', expected: { flow: 'card-lost', version: 'v002' } } });
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Version' }), 'v003');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Switch to card-lost v3' }));
    expect(await within(dialog).findByText(/Someone changed this phone number first/)).toBeTruthy();
    await waitFor(() => { expect(within(dialog).getByText(/Main line runs card-lost v1 now/)).toBeTruthy(); });
  });

  it('keeps the dialog and the chosen version on flows_busy, with retry copy and no refresh', async () => {
    setFixtureUser('admin');
    renderApp('/lines');
    const dialog = await change('Main line');
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Version' }), 'v003');
    setTransport((req) => fixtureTransport(req.url.endsWith('/bind') ? { ...req, scenario: 'flows_busy' } : req));
    await userEvent.click(within(dialog).getByRole('button', { name: 'Switch to card-lost v3' }));
    expect(await within(dialog).findByText(/Someone else is changing the flows/)).toBeTruthy();
    expect(within(dialog).queryByText(/Someone changed this phone number first/)).toBeNull();
    expect(within(dialog).queryByText(/Not changed. The server refused/)).toBeNull();
    expect(within(dialog).getByRole('combobox', { name: 'Version' }).textContent).toContain('v3');
    expect(within(dialog).getByRole('button', { name: 'Switch to card-lost v3' })).toBeTruthy();
  });

  it('gives refusal reasons in words, never the code', async () => {
    setFixtureUser('admin');
    renderApp('/lines');
    const dialog = await change('Main line');
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Flow' }), 'dispute-intake');
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Version' }), 'v002');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Switch to dispute-intake v2' }));
    expect(await within(dialog).findByText('This version is still a draft. Publish it first.')).toBeTruthy();
    expect(within(dialog).getByText('This version has not passed the gate checks.')).toBeTruthy();
    expect(within(dialog).queryByText(/version_candidate/)).toBeNull();
  });

  it('says the binding was put back when the call service is down', async () => {
    setFixtureUser('admin');
    renderApp('/lines');
    const dialog = await change('Main line');
    await pickOption(userEvent.setup(), within(dialog).getByRole('combobox', { name: 'Version' }), 'v003');
    setTransport((req) => fixtureTransport(req.url.endsWith("/bind") ? { ...req, scenario: 'unavailable' } : req));
    await userEvent.click(within(dialog).getByRole('button', { name: 'Switch to card-lost v3' }));
    expect(await within(dialog).findByText(/Phone numbers are not available/)).toBeTruthy();
  });

  it('closes on Escape and returns focus to the button that opened it', async () => {
    setFixtureUser('admin');
    renderApp('/lines');
    const opener = within(await rowOf('Main line')).getByRole('button', { name: /Change the version/ });
    await userEvent.click(opener);
    await screen.findByRole('dialog');
    await userEvent.keyboard('{Escape}');
    await waitFor(() => { expect(document.activeElement).toBe(opener); });
  });

  it.each([
    ['empty', 'No phone numbers yet'],
    ['error', 'Could not load phone numbers.'],
    ['forbidden', /Not available/],
  ] as const)('shows the %s state', async (scenario, text) => {
    setFixtureUser('admin');
    scenarioFor(/\/api\/lines$/, scenario);
    renderApp('/lines');
    expect(await screen.findByText(text)).toBeTruthy();
  });

  it('shows loading rows while the list is slow', async () => {
    setFixtureUser('admin');
    scenarioFor(/\/api\/lines$/, 'hang');
    renderApp('/lines');
    expect(await screen.findByRole('status', { name: 'Loading phone numbers' })).toBeTruthy();
  });

  it('says so, and offers Retry, when the versions fail to load', async () => {
    setFixtureUser('admin');
    scenarioFor(/\/api\/flows$/, 'error');
    renderApp('/lines');
    expect(await screen.findByText('Could not load the versions.')).toBeTruthy();
    const button = within(await rowOf('Main line')).getByRole('button', { name: /Change the version/ });
    expect(button.getAttribute('aria-disabled')).toBe('true');
    setTransport(fixtureTransport);
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => { expect(button.getAttribute('aria-disabled')).not.toBe('true'); });
  });

  it('keeps Change version usable while versions load, and says so only in the dialog', async () => {
    setFixtureUser('admin');
    scenarioFor(/\/api\/flows$/, 'hang');
    renderApp('/lines');
    const button = within(await rowOf('Main line')).getByRole('button', { name: /Change the version/ });
    expect(button.getAttribute('aria-disabled')).toBeNull();
    expect(screen.queryByText('Loading versions…')).toBeNull();
    await userEvent.click(button);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).queryByRole('combobox')).toBeNull();
    expect(within(dialog).getByRole('button', { name: /^Switch to/ }).getAttribute('aria-disabled')).toBe('true');
  });

  it('keeps a flow and version the list no longer has as a labelled choice', async () => {
    setFixtureUser('admin');
    setTransport(async (req) => {
      const res = await fixtureTransport(req);
      if (!req.url.endsWith('/api/flows')) return res;
      const body = (await res.json()) as { items: { name: string }[] };
      return new Response(JSON.stringify({ ...body, items: body.items.filter((f) => f.name !== 'card-lost') }), { status: 200, headers: { 'content-type': 'application/json' } });
    });
    renderApp('/lines');
    const dialog = await change('Main line');
    const flowBox = within(dialog).getByRole('combobox', { name: 'Flow' });
    const versionBox = within(dialog).getByRole('combobox', { name: 'Version' });
    expect(flowBox.textContent).toContain('card-lost (not in the list)');
    expect(versionBox.textContent).toContain('v2 (not in the list, current)');
    await userEvent.click(flowBox);
    const flowOption = await screen.findByRole('option', { name: 'card-lost (not in the list)' });
    expect(flowOption.getAttribute('data-value')).toBe('card-lost');
    expect(flowOption.getAttribute('aria-selected')).toBe('true');
    await userEvent.keyboard('{Escape}');
    await userEvent.click(versionBox);
    const versionOption = await screen.findByRole('option', { name: 'v2 (not in the list, current)' });
    expect(versionOption.getAttribute('data-value')).toBe('v002');
    expect(versionOption.getAttribute('aria-selected')).toBe('true');
    await userEvent.keyboard('{Escape}');
  });

  it('restores the current version when the unlisted flow is picked again', async () => {
    setFixtureUser('admin');
    setTransport(async (req) => {
      const res = await fixtureTransport(req);
      if (!req.url.endsWith('/api/flows')) return res;
      const body = (await res.json()) as { items: { name: string }[] };
      return new Response(JSON.stringify({ ...body, items: body.items.filter((f) => f.name !== 'card-lost') }), { status: 200, headers: { 'content-type': 'application/json' } });
    });
    renderApp('/lines');
    const dialog = await change('Main line');
    const flow = within(dialog).getByRole('combobox', { name: 'Flow' });
    await userEvent.click(flow);
    const other = (await screen.findAllByRole('option')).map((o) => o.getAttribute('data-value') ?? '').find((v) => v !== 'card-lost') ?? '';
    await userEvent.keyboard('{Escape}');
    await pickOption(userEvent.setup(), flow, other);
    await pickOption(userEvent.setup(), flow, 'card-lost');
    expect(within(dialog).getByRole('combobox', { name: 'Version' }).textContent).toContain('v2');
    expect(within(dialog).getByRole('button', { name: 'Switch to card-lost v2' })).toBeTruthy();
  });
});
