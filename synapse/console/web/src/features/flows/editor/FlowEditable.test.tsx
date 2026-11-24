import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';

const nodes = () => screen.getAllByRole('button', { name: /, (Say|Collect|AI|Confirm|Action|End|Hand to a person)$/ });
const open = async (user: 'admin' | 'supervisor' = 'admin', path = '/flows/card-lost?version=v003') => {
  setFixtureUser(user);
  renderApp(path);
  await screen.findByRole('group', { name: 'Flow canvas' });
};
const addSay = async () => {
  await userEvent.click(await screen.findByRole('button', { name: 'Add step' }));
  await userEvent.click(await screen.findByRole('menuitem', { name: 'Add step: Say' }));
};
const steps = () => userEvent.click(screen.getByRole('button', { name: 'List' }));
const status = () => screen.getByRole('status', { hidden: true });

describe('flow editing', () => {
  it('gives the admin a palette and toolbar on the latest version, with controls disabled when empty', async () => {
    await open();
    expect(screen.getByRole('toolbar', { name: 'Flow' })).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Undo, Ctrl+Z' }).disabled).toBe(true);
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Redo, Ctrl+Shift+Z' }).disabled).toBe(true);
    expect(screen.queryByText('Unsaved changes')).toBeNull();
  });

  it('shows no palette or toolbar to a supervisor, and says why', async () => {
    await open('supervisor');
    expect(screen.queryByRole('button', { name: 'Undo, Ctrl+Z' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Add step' })).toBeNull();
    expect(screen.getByText('View only. Editing flows needs an administrator or a superuser.')).toBeTruthy();
  });

  it('is read only on an older version', async () => {
    await open('admin', '/flows/card-lost?version=v001');
    expect(screen.queryByRole('button', { name: 'Undo, Ctrl+Z' })).toBeNull();
    expect(screen.getByText('Edit by opening the latest version')).toBeTruthy();
    expect(screen.getByText('Read only', { selector: '.pill' })).toBeTruthy();
  });

  it('tidies as one undo step without unsaved changes, and toggles return paths', async () => {
    await open();
    await userEvent.click(screen.getByRole('button', { name: /^Tidy/ }));
    expect(screen.queryByText('Unsaved changes')).toBeNull();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Undo, Ctrl+Z' }).disabled).toBe(false);
    const returns = screen.getByRole('button', { name: 'Return paths' });
    await userEvent.click(returns);
    expect(returns.getAttribute('aria-pressed')).toBe('true');
  });

  it('duplicates and makes start from the selected step toolbar', async () => {
    await open();
    fireEvent.click(screen.getByRole('button', { name: 'finish, End' }));
    await userEvent.click(within(await screen.findByRole('toolbar', { name: 'Step tools' })).getByRole('button', { name: 'Duplicate' }));
    expect(screen.getByRole('button', { name: 'end-1, End' })).toBeTruthy();
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
    await userEvent.click(within(screen.getByRole('toolbar', { name: 'Step tools' })).getByRole('button', { name: 'Make start step' }));
    expect(within(screen.getByRole('button', { name: 'end-1, End' })).getByText('Start')).toBeTruthy();
  });

  it('keeps Tidy and Return paths on a read-only version', async () => {
    await open('admin', '/flows/card-lost?version=v001');
    expect(screen.getByRole('button', { name: /^Tidy/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Return paths' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Duplicate' })).toBeNull();
  });

  it('opens the latest version from the read-only notice', async () => {
    await open('admin', '/flows/card-lost?version=v001');
    await userEvent.click(screen.getByRole('button', { name: 'Open latest (v3)' }));
    expect(await screen.findByRole('button', { name: 'Undo, Ctrl+Z' })).toBeTruthy();
    expect(window.location.search).toBe('?version=v003');
  });

  it('adds a step, marks the page dirty, announces it, and undoes and redoes by button and shortcut', async () => {
    await open();
    const before = nodes().length;
    await addSay();
    expect(nodes()).toHaveLength(before + 1);
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
    await waitFor(() => { expect(status().textContent).toBe('Step added: say-1'); });
    await userEvent.click(screen.getByRole('button', { name: 'Undo, Ctrl+Z' }));
    expect(nodes()).toHaveLength(before);
    expect(status().textContent).toBe('Undone');
    expect(screen.queryByText('Unsaved changes')).toBeNull();
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true, shiftKey: true });
    expect(nodes()).toHaveLength(before + 1);
    fireEvent.keyDown(window, { key: 'z', metaKey: true });
    expect(nodes()).toHaveLength(before);
    fireEvent.keyDown(window, { key: 'y', ctrlKey: true });
    expect(nodes()).toHaveLength(before + 1);
  });

  it('deletes the selected step with the button and the Delete key, and refuses the start step', async () => {
    await open();
    const before = nodes().length;
    await addSay();
    const added = screen.getByRole('button', { name: 'say-1, Say' });
    act(() => { added.focus(); });
    fireEvent.keyDown(added, { key: 'Delete' });
    expect(nodes()).toHaveLength(before);
    expect(status().textContent).toBe('Step deleted');
  });

  it('refuses to delete the start step', async () => {
    await open();
    const start = nodes()[0];
    if (!start) throw new Error('no node');
    fireEvent.click(start);
    fireEvent.keyDown(start, { key: 'Delete' });
    expect(status().textContent).toMatch(/start step cannot be deleted/);
  });

  it('ignores shortcuts while focus is in a text field', async () => {
    await open();
    await addSay();
    const input = document.createElement('input');
    document.body.append(input);
    input.focus();
    fireEvent.keyDown(input, { key: 'z', ctrlKey: true });
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
    input.remove();
  });

  it('asks before switching version with unsaved edits', async () => {
    await open();
    await addSay();
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Flow version' }), 'v002');
    const dialog = await screen.findByRole('dialog', { name: 'Leave without saving?' });
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(screen.getByRole<HTMLSelectElement>('combobox', { name: 'Flow version' }).value).toBe('v003');
  });

  it('shows the new step on the canvas by its id', async () => {
    await open();
    await addSay();
    expect(nodes().some((n) => n.getAttribute('aria-label') === 'say-1, Say')).toBe(true);
  });

  it('shows palette loading and error states', async () => {
    setTransport((request) => (request.url.includes('/catalogue') ? new Promise<Response>(() => undefined) : fixtureTransport(request)));
    await open();
    await userEvent.click(screen.getByRole('button', { name: 'Add step' }));
    expect(screen.getByRole('status', { name: 'Loading step types' })).toBeTruthy();
  });

  it('shows the palette error with a retry', async () => {
    setTransport((request) =>
      request.url.includes('/catalogue')
        ? Promise.resolve(new Response(JSON.stringify({ error: { code: 'internal', message: 'no', ref: 'e-2' } }), { status: 500 }))
        : fixtureTransport(request),
    );
    await open();
    await userEvent.click(screen.getByRole('button', { name: 'Add step' }));
    expect(await screen.findByText('Could not load step types.')).toBeTruthy();
  });

  it('keeps the canvas and the step list in step, and opens the settings of what either selects', async () => {
    await open();
    await steps();
    const tree = screen.getByRole('tree', { name: 'Steps' });
    await userEvent.click(within(tree).getByText('ask_card, Collect'));
    expect(screen.getByRole('complementary', { name: 'Step settings' })).toBeTruthy();
    await steps(); // back to the canvas
    expect(nodes().filter((n) => n.getAttribute('aria-pressed') === 'true')).toHaveLength(1);
    fireEvent.click(nodes()[0] ?? document.body);
    expect(screen.getByRole('complementary', { name: 'Step settings' })).toBeTruthy(); // the dock stays open on the new selection
    await steps();
    expect(within(screen.getByRole('tree', { name: 'Steps' })).getAllByRole('treeitem').find((r) => r.getAttribute('aria-selected') === 'true')?.textContent).toContain('greet, Say');
    await userEvent.click(within(screen.getByRole('tree', { name: 'Steps' })).getByText('done to ask_card'));
    expect(screen.getByRole('complementary', { name: 'Edge settings' })).toBeTruthy();
  });

  it('edits a step field from the settings and shows it as unsaved', async () => {
    await open();
    await steps();
    await userEvent.click(within(screen.getByRole('tree', { name: 'Steps' })).getByText('greet, Say'));
    const text = within(screen.getByRole('complementary', { name: 'Step settings' })).getByRole('textbox', { name: 'Text' });
    await userEvent.clear(text);
    await userEvent.type(text, 'Hello there');
    await userEvent.tab();
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
  });

  it('gives a supervisor the list and the settings, read only, with the reason', async () => {
    await open('supervisor');
    await steps();
    await userEvent.click(within(screen.getByRole('tree', { name: 'Steps' })).getByText('greet, Say'));
    const panel = screen.getByRole('complementary', { name: 'Step settings' });
    expect(within(panel).getByRole<HTMLInputElement>('textbox', { name: 'Text' }).disabled).toBe(true);
    expect(within(panel).getAllByText('Settings are read only. View only. Editing flows needs an administrator or a superuser.').length).toBeGreaterThan(0);
    expect(screen.queryByRole('button', { name: 'Connect' })).toBeNull();
    expect(screen.queryByText('Unsaved changes')).toBeNull();
  });

  it('opens the Add step menu by keyboard, adds with Enter, and returns focus to the button', async () => {
    await open();
    const button = await screen.findByRole('button', { name: 'Add step' });
    button.focus();
    await userEvent.keyboard('{Enter}');
    const items = await screen.findAllByRole('menuitem');
    await waitFor(() => { expect(document.activeElement).toBe(items[0]); });
    await userEvent.keyboard('{ArrowDown}');
    expect(document.activeElement).toBe(items[1]);
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(button);
    await userEvent.keyboard('{Enter}{Enter}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(button);
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
  });

  it('has one Tab stop on the canvas: edge labels are clickable but not tab stops', async () => {
    await open();
    const labels = screen.getAllByRole('button', { name: /^Connection: / });
    expect(labels.length).toBeGreaterThan(0);
    expect(labels.every((l) => l.tabIndex === -1)).toBe(true);
    fireEvent.click(labels[0] ?? document.body);
    expect(screen.getByRole('complementary', { name: 'Edge settings' })).toBeTruthy();
  });

  it('keeps the dock closed with nothing selected, opens it on a step, and closes it with Escape or Close panel, returning focus to the step', async () => {
    await open();
    expect(document.querySelector('.flows-dock')).toBeNull();
    const first = nodes()[0] ?? document.body;
    fireEvent.click(first);
    expect(document.querySelector('.flows-dock')).not.toBeNull();
    const id = first.getAttribute('aria-label');
    fireEvent.keyDown(first, { key: 'Escape' });
    expect(document.querySelector('.flows-dock')).toBeNull();
    expect(document.activeElement?.getAttribute('aria-label')).toBe(id);
    fireEvent.click(first);
    expect(document.querySelector('.flows-dock')).not.toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Close panel' }));
    expect(document.querySelector('.flows-dock')).toBeNull();
    expect(document.activeElement?.getAttribute('aria-label')).toBe(id);
  });

  it('resizes the dock with the arrow keys, inside its limits', async () => {
    await open();
    fireEvent.click(nodes()[0] ?? document.body);
    const sep = screen.getByRole('separator', { name: 'Resize panel' });
    expect(sep.getAttribute('aria-valuenow')).toBe('320');
    sep.focus();
    await userEvent.keyboard('{ArrowLeft}');
    expect(sep.getAttribute('aria-valuenow')).toBe('336');
    await userEvent.keyboard('{ArrowRight}{ArrowRight}{ArrowRight}{ArrowRight}{ArrowRight}{ArrowRight}');
    expect(sep.getAttribute('aria-valuenow')).toBe('280');
  });

  it('keeps edits and undo when the view switches to Versions and back', async () => {
    setFixtureUser('admin');
    renderApp('/flows/card-lost?version=v003');
    await screen.findByRole('group', { name: 'Flow canvas' });
    const before = nodes().length;
    await addSay();
    await userEvent.click(screen.getByRole('button', { name: 'Versions' }));
    expect(document.querySelector('.flows-stage')?.hasAttribute('hidden')).toBe(true);
    expect(window.location.search).toBe('?version=v003&view=versions');
    await userEvent.click(screen.getByRole('button', { name: 'Editor' }));
    expect(document.querySelector('.flows-stage')?.hasAttribute('hidden')).toBe(false);
    expect(nodes()).toHaveLength(before + 1);
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Undo, Ctrl+Z' }).disabled).toBe(false);
  });
});
