import { act, cleanup, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { pickOption } from '@/test/pick';

const canvas = () => screen.findByRole('group', { name: 'Flow canvas' });
const rowOf = (version: string) => {
  const found = screen.getAllByRole('row').find((r) => within(r).queryByText(version) !== null);
  if (!found) throw new Error(`no row for ${version}`);
  return found;
};
const versionSelect = () => screen.findByRole('combobox', { name: 'Flow version' });

describe('flow page', () => {
  it('opens the active version by default, with its state and short sha', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost');
    await screen.findByRole('heading', { level: 1, name: 'card-lost' });
    expect((await versionSelect()).textContent).toMatch(/^v2\b/);
    expect(screen.getByText('Published', { selector: '.pill' })).toBeTruthy();
    expect(within(await canvas()).getAllByRole('button', { name: /, (Say|Collect|AI|Confirm|Action|End|Hand to a person)$/ })).toHaveLength(8);
    expect(screen.getByRole('link', { name: 'All call flows' }).getAttribute('href')).toBe('/flows');
  });

  it('the View tabs keep focus on the tabs through Home, End and the arrows, and switch the view each time', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost');
    const tabs = await screen.findByRole('tablist', { name: 'View' });
    const tab = (name: string) => within(screen.getByRole('tablist', { name: 'View' })).getByRole('tab', { name });
    act(() => { within(tabs).getByRole('tab', { name: 'Editor' }).focus(); });
    for (const [key, name] of [['{End}', 'Versions'], ['{Home}', 'Editor'], ['{ArrowRight}', 'Changes'], ['{ArrowLeft}', 'Editor']] as const) {
      await userEvent.keyboard(key);
      await waitFor(() => { expect(tab(name).getAttribute('aria-selected')).toBe('true'); });
      await waitFor(() => { expect(document.activeElement).toBe(tab(name)); });
    }
  });

  it('falls back to the latest version when none is active', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/dispute-intake');
    expect((await versionSelect()).textContent).toMatch(/^v2\b/);
    expect(screen.getByText('Draft', { selector: '.pill' })).toBeTruthy();
  });

  it('follows ?version= and changes it from the select', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost?version=v003');
    const select = await versionSelect();
    expect(select.textContent).toMatch(/^v3\b/);
    await canvas();
    await pickOption(userEvent.setup(), select, 'v001');
    expect(select.textContent).toMatch(/^v1\b/);
    expect(window.location.search).toBe('?version=v001');
    expect(screen.getByText('Retired', { selector: '.pill' })).toBeTruthy();
  });

  it('reads Set up / Flow editor in the breadcrumb', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost');
    await versionSelect();
    expect(screen.getByRole('navigation', { name: 'Breadcrumb' }).textContent).toBe('Set up / Flow editor');
  });

  it('says so when the version in the URL does not exist', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost?version=v099');
    expect(await screen.findByText('There is no version v99 of this flow.')).toBeTruthy();
  });

  it('renders the 40-step flow', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/branch-hours');
    expect(await within(await canvas()).findAllByRole('button', { name: /, (Say|Collect|End)$/ })).toHaveLength(40);
  });

  it('gives a role without flows.read the forbidden screen', async () => {
    renderApp('/flows/card-lost');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(screen.queryByRole('group', { name: 'Flow canvas' })).toBeNull();
  });
});

describe('flow editor bar', () => {
  it('holds the flow name as the page heading in one toolbar, with a View switch of Editor, Changes and Versions', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost');
    const bar = await screen.findByRole('toolbar', { name: 'Flow' });
    expect(within(bar).getByRole('heading', { level: 1, name: 'card-lost' })).toBeTruthy();
    const view = within(bar).getByRole('tablist', { name: 'View' });
    expect(within(view).getAllByRole('tab').map((b) => b.textContent)).toEqual(['Editor', 'Changes', 'Versions']);
    expect(within(bar).queryByRole('button', { name: 'Runs' })).toBeNull();
  });

  it('shows the bar with the version select while the version request is pending', async () => {
    setFixtureUser('supervisor');
    setTransport((request) => (request.url.includes('/versions/') ? new Promise<Response>(() => undefined) : fixtureTransport(request)));
    renderApp('/flows/card-lost');
    const bar = await screen.findByRole('toolbar', { name: 'Flow' });
    expect(within(bar).getByRole('combobox', { name: 'Flow version' })).toBeTruthy();
  });
});

describe('flow canvas states', () => {
  const failing = (status: number, code: string) => {
    setTransport((request) =>
      request.url.includes('/versions/')
        ? Promise.resolve(new Response(JSON.stringify({ error: { code, message: 'no', ref: 'e-1' } }), { status }))
        : fixtureTransport(request),
    );
  };

  it('shows forbidden when the API refuses the version', async () => {
    setFixtureUser('supervisor');
    failing(403, 'forbidden');
    renderApp('/flows/card-lost');
    expect(await screen.findByText(/This flow needs a supervisor, a flow designer, an administrator or a superuser/)).toBeTruthy();
  });

  it('shows the error with its ref', async () => {
    setFixtureUser('supervisor');
    failing(500, 'internal');
    renderApp('/flows/card-lost');
    const alert = await screen.findByText('Could not load this flow version.');
    expect(alert).toBeTruthy();
    await waitFor(() => { expect(screen.getByText(/Error ref e-1/)).toBeTruthy(); });
  });

  it('shows a loading skeleton while the version is pending', async () => {
    setFixtureUser('supervisor');
    setTransport((request) => (request.url.includes('/versions/') ? new Promise<Response>(() => undefined) : fixtureTransport(request)));
    renderApp('/flows/card-lost');
    expect(await screen.findByRole('status', { name: 'Loading flow version' })).toBeTruthy();
  });
});


describe('Changes view', () => {
  const openChanges = async () => {
    setFixtureUser('admin');
    renderApp('/flows/lost_card_line?version=v005');
    await canvas();
    await userEvent.click(screen.getByRole('tab', { name: 'Changes' }));
    return screen.findByRole('region', { name: 'Changes' });
  };

  it('shows the diff on the canvas and the list in the dock', async () => {
    const dock = await openChanges();
    expect(await within(dock).findByRole('heading', { name: 'Changes from v4 to v5' })).toBeTruthy();
    expect(within(dock).getByRole('combobox', { name: 'Compare with' }).textContent).toBe('v4');
    expect(await within(dock).findByText(/1 step added, 1 changed, 6 connections added, description changed/)).toBeTruthy();
    expect(within(dock).getByText('The description changed.')).toBeTruthy();
    const added = within(dock).getByRole('button', { name: /^Added order_confirm Confirm/ });
    expect(within(added).getByText('Added')).toBeTruthy();
    const changed = within(dock).getByRole('button', { name: /^Changed lost_card Tools/ });
    expect(within(changed).getByText('Changed')).toBeTruthy();
    // The new tool is a chip, not JSON text.
    expect(within(changed).getByText('order_replacement_card')).toBeTruthy();
    expect(within(changed).queryByText(/\[/)).toBeNull();
    expect(window.location.search).toBe('?version=v005&view=changes&from=v004');
  });

  it('marks the canvas, is read only and selects a step from its card', async () => {
    const dock = await openChanges();
    await within(dock).findByText(/1 step added/);
    expect(screen.getByRole('button', { name: 'order_confirm, Confirm, added' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Add step' })).toBeNull();
    await userEvent.click(within(dock).getByRole('button', { name: /^Changed lost_card Tools/ }));
    expect(screen.getByRole('button', { name: 'lost_card, AI, changed' }).getAttribute('aria-pressed')).toBe('true');
    // Publish and Reject sit at the foot of the list.
    const foot = within(dock).getByRole('group', { name: 'Review actions' });
    expect(within(foot).getByRole('button', { name: 'Publish v5' })).toBeTruthy();
    expect(within(foot).getByRole('button', { name: 'Reject…' })).toBeTruthy();
  });

  it('follows ?from= and changes it from the select', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost?version=v003&view=changes&from=v001');
    const dock = await screen.findByRole('region', { name: 'Changes' });
    expect(await within(dock).findByRole('heading', { name: 'Changes from v1 to v3' })).toBeTruthy();
    await pickOption(userEvent.setup(), within(dock).getByRole('combobox', { name: 'Compare with' }), 'v002');
    expect(await within(dock).findByRole('heading', { name: 'Changes from v2 to v3' })).toBeTruthy();
    expect(window.location.search).toBe('?version=v003&view=changes&from=v002');
  });

  it('says unsaved edits are not shown, and keeps them for the Editor', async () => {
    setFixtureUser('admin');
    renderApp('/flows/lost_card_line?version=v005');
    await canvas();
    const before = within(screen.getByRole('group', { name: 'Flow canvas' })).getAllByRole('button', { name: /, (AI|Confirm|Action|Hand to a person|End|Say)/ }).length;
    await userEvent.click(screen.getByRole('button', { name: 'Add step' }));
    await userEvent.click(await screen.findByRole('option', { name: 'Add step: Say' }));
    await userEvent.click(screen.getByRole('tab', { name: 'Changes' }));
    expect(await screen.findByText('Unsaved edits are not shown here. Save draft to include them.')).toBeTruthy();
    await userEvent.click(screen.getByRole('tab', { name: 'Editor' }));
    expect(screen.queryByText('Unsaved edits are not shown here. Save draft to include them.')).toBeNull();
    expect(within(await canvas()).getAllByRole('button', { name: /, (AI|Confirm|Action|Hand to a person|End|Say)/ })).toHaveLength(before + 1);
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Undo, Ctrl+Z' }).disabled).toBe(false);
  });
});

describe('Changes view: which versions', () => {
  const dockFor = async (path: string, user: 'admin' | 'supervisor' = 'supervisor') => {
    setFixtureUser(user);
    renderApp(path);
    return screen.findByRole('region', { name: 'Changes' });
  };

  it('with one version only, says there is nothing to compare and stays read only', async () => {
    const dock = await dockFor('/flows/branch-hours?version=v001&view=changes');
    expect(await within(dock).findByText('There is no older version to compare with.')).toBeTruthy();
    expect(within(dock).getByRole('heading', { name: 'Changes in v1' })).toBeTruthy();
    expect(within(dock).queryByRole('combobox', { name: 'Compare with' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Add step' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Tidy L' })).toBeNull();
  });

  it('shows from the older to the newer when ?to= names a newer version: Changes still reads from the older to the newer', async () => {
    const dock = await dockFor('/flows/card-lost?version=v002&view=changes&to=v003');
    expect(await within(dock).findByRole('heading', { name: 'Changes from v2 to v3' })).toBeTruthy();
  });

  it('keeps the span canonical when ?to= names a newer version: From only changes from, and a reload shows the same diff', async () => {
    const url = '/flows/card-lost?version=v001&view=changes&to=v003';
    const dock = await dockFor(url);
    expect(await within(dock).findByRole('heading', { name: 'Changes from v2 to v3' })).toBeTruthy();
    const select = within(dock).getByRole('combobox', { name: 'Compare with' });
    await userEvent.click(select);
    expect(within(await screen.findByRole('listbox')).getAllByRole('option').map((o) => o.textContent)).toEqual(['v2', 'v1']);
    await userEvent.keyboard('{Escape}');
    await pickOption(userEvent.setup(), select, 'v001');
    expect(await within(dock).findByRole('heading', { name: 'Changes from v1 to v3' })).toBeTruthy();
    expect(window.location.search).toBe('?version=v001&view=changes&from=v001&to=v003');
    cleanup();
    const again = await dockFor(window.location.pathname + window.location.search);
    expect(await within(again).findByRole('heading', { name: 'Changes from v1 to v3' })).toBeTruthy();
    // switching view and back writes the same span
    await userEvent.click(screen.getByRole('tab', { name: 'Editor' }));
    await userEvent.click(screen.getByRole('tab', { name: 'Changes' }));
    expect(window.location.search).toBe('?version=v001&view=changes&from=v001&to=v003');
  });

  it('has a View tab panel that every view tab controls, named by the selected tab', async () => {
    setFixtureUser('supervisor');
    renderApp('/flows/card-lost?version=v003');
    await screen.findByRole('toolbar', { name: 'Flow' });
    const panel = document.querySelector('[role="tabpanel"].flows-editable-panel');
    expect(panel).not.toBeNull();
    for (const name of ['Editor', 'Changes', 'Versions']) expect(screen.getByRole('tab', { name }).getAttribute('aria-controls')).toBe(panel?.id);
    expect(panel?.getAttribute('aria-labelledby')).toBe(screen.getByRole('tab', { name: 'Editor' }).id);
    await userEvent.click(screen.getByRole('tab', { name: 'Versions' }));
    expect(panel?.getAttribute('aria-labelledby')).toBe(screen.getByRole('tab', { name: 'Versions' }).id);
  });

  it('still follows the older ?compare= link form, and reads a ?to= older than the open version as the other end', async () => {
    const dock = await dockFor('/flows/card-lost?version=v003&view=changes&compare=v001');
    expect(await within(dock).findByRole('heading', { name: 'Changes from v1 to v3' })).toBeTruthy();
    cleanup();
    const again = await dockFor('/flows/card-lost?version=v003&view=changes&to=v001');
    expect(await within(again).findByRole('heading', { name: 'Changes from v1 to v3' })).toBeTruthy();
  });

  it('opens the oldest version with nothing newer asked: nothing older to compare with', async () => {
    const dock = await dockFor('/flows/card-lost?version=v001&view=changes');
    expect(await within(dock).findByText('There is no older version to compare with.')).toBeTruthy();
  });

  it('compares a published version with the one before it, not with a newer draft', async () => {
    const dock = await dockFor('/flows/lost_card_line?version=v005&view=changes');
    expect(await within(dock).findByRole('heading', { name: 'Changes from v4 to v5' })).toBeTruthy();
  });

  it('can be closed and shown again, and turns Save draft and Undo off', async () => {
    const dock = await dockFor('/flows/card-lost?version=v003&view=changes', 'admin');
    await within(dock).findByRole('heading', { name: 'Changes from v2 to v3' });
    expect(screen.getByRole('button', { name: 'Save draft' }).getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Undo, Ctrl+Z' }).disabled).toBe(true);
    await userEvent.click(within(dock).getByRole('button', { name: 'Close panel' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Show changes' }));
    expect(await screen.findByRole('heading', { name: 'Changes from v2 to v3' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Show changes' })).toBeNull();
  });
});

describe('Versions view', () => {
  it('shows the table instead of the canvas', async () => {
    setFixtureUser('admin');
    renderApp('/flows/lost_card_line?version=v005');
    await canvas();
    await userEvent.click(screen.getByRole('tab', { name: 'Versions' }));
    expect(await screen.findByRole('table', { name: 'Versions of lost_card_line' })).toBeTruthy();
    expect(screen.queryByRole('group', { name: 'Flow canvas' })).toBeNull();
  });

  it('asks before Open or Review discards unsaved edits', async () => {
    setFixtureUser('admin');
    renderApp('/flows/lost_card_line?version=v005');
    await canvas();
    await userEvent.click(screen.getByRole('button', { name: 'Add step' }));
    await userEvent.click(await screen.findByRole('option', { name: 'Add step: Say' }));
    await userEvent.click(screen.getByRole('tab', { name: 'Versions' }));
    await screen.findByRole('table', { name: 'Versions of lost_card_line' });
    const row = rowOf('v4');
    await userEvent.click(within(row).getByRole('button', { name: 'Open' }));
    const ask = await screen.findByRole('dialog', { name: 'Leave without saving?' });
    await userEvent.click(within(ask).getByRole('button', { name: 'Cancel' }));
    expect(window.location.search).toBe('?version=v005&view=versions');
    await userEvent.click(within(row).getByRole('button', { name: 'Open' }));
    await userEvent.click(within(await screen.findByRole('dialog', { name: 'Leave without saving?' })).getByRole('button', { name: 'Discard edits' }));
    await waitFor(() => { expect(window.location.search).toBe('?version=v004'); });
    expect(await canvas()).toBeTruthy();
  });

  it('opens a draft in Changes from Review', async () => {
    setFixtureUser('admin');
    renderApp('/flows/lost_card_line?version=v004&view=versions');
    await screen.findByRole('table', { name: 'Versions of lost_card_line' });
    const row = rowOf('v5');
    await userEvent.click(within(row).getByRole('button', { name: 'Review' }));
    expect(await screen.findByRole('heading', { name: 'Changes from v4 to v5' })).toBeTruthy();
    expect(window.location.search).toBe('?version=v005&view=changes&from=v004');
  });
});
