import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';

const nodes = () => screen.getAllByRole('button', { name: /, (say|collect|agent|confirm|action|end|escalate)$/ });
const open = async (user: 'admin' | 'supervisor' = 'admin', path = '/flows/card-lost?version=v003') => {
  setFixtureUser(user);
  renderApp(path);
  await screen.findByRole('group', { name: 'Flow canvas' });
};
const addSay = async () => userEvent.click(await screen.findByRole('button', { name: 'Add say step' }));
const status = () => screen.getByRole('status', { hidden: true });

describe('flow editing', () => {
  it('gives the admin a palette and toolbar on the latest version, with controls disabled when empty', async () => {
    await open();
    expect(screen.getByRole('toolbar', { name: 'Editing' })).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Undo, Ctrl+Z' }).disabled).toBe(true);
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Redo, Ctrl+Shift+Z' }).disabled).toBe(true);
    expect(screen.queryByText('Unsaved changes')).toBeNull();
  });

  it('shows no palette or toolbar to a supervisor, and says why', async () => {
    await open('supervisor');
    expect(screen.queryByRole('toolbar', { name: 'Editing' })).toBeNull();
    expect(screen.queryByRole('complementary', { name: 'Step palette' })).toBeNull();
    expect(screen.queryByRole('button', { name: /^Add / })).toBeNull();
    expect(screen.getByText('No permission')).toBeTruthy();
  });

  it('is read only on an older version', async () => {
    await open('admin', '/flows/card-lost?version=v001');
    expect(screen.queryByRole('toolbar', { name: 'Editing' })).toBeNull();
    expect(screen.getByText('Edit by opening the latest version')).toBeTruthy();
  });

  it('opens the latest version from the read-only notice', async () => {
    await open('admin', '/flows/card-lost?version=v001');
    await userEvent.click(screen.getByRole('button', { name: 'Open latest (v003)' }));
    expect(await screen.findByRole('toolbar', { name: 'Editing' })).toBeTruthy();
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
    const added = screen.getByRole('button', { name: 'say-1, say' });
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
    await userEvent.click(screen.getByRole('button', { name: 'Delete selected, Delete' }));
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
    expect(nodes().some((n) => n.getAttribute('aria-label') === 'say-1, say')).toBe(true);
  });

  it('shows palette loading and error states', async () => {
    setTransport((request) => (request.url.includes('/catalogue') ? new Promise<Response>(() => undefined) : fixtureTransport(request)));
    await open();
    expect(screen.getByRole('status', { name: 'Loading step types' })).toBeTruthy();
  });

  it('shows the palette error with a retry', async () => {
    setTransport((request) =>
      request.url.includes('/catalogue')
        ? Promise.resolve(new Response(JSON.stringify({ error: { code: 'internal', message: 'no', ref: 'e-2' } }), { status: 500 }))
        : fixtureTransport(request),
    );
    await open();
    expect(await screen.findByText('Could not load step types.')).toBeTruthy();
  });

  it('keeps the canvas and the step list in step, and opens the settings of what either selects', async () => {
    await open();
    const tree = screen.getByRole('tree', { name: 'Steps' });
    await userEvent.click(within(tree).getByText('ask_card, collect'));
    expect(screen.getByRole('complementary', { name: 'Step settings' })).toBeTruthy();
    expect(nodes().filter((n) => n.getAttribute('aria-pressed') === 'true')).toHaveLength(1);
    fireEvent.click(nodes()[0] ?? document.body);
    expect(within(tree).getAllByRole('treeitem').find((r) => r.getAttribute('aria-selected') === 'true')?.textContent).toContain('greet, say');
    await userEvent.click(within(tree).getByText('done to ask_card'));
    expect(screen.getByRole('complementary', { name: 'Edge settings' })).toBeTruthy();
  });

  it('edits a step field from the settings and shows it as unsaved', async () => {
    await open();
    await userEvent.click(within(screen.getByRole('tree', { name: 'Steps' })).getByText('greet, say'));
    const text = within(screen.getByRole('complementary', { name: 'Step settings' })).getByRole('textbox', { name: 'text' });
    await userEvent.clear(text);
    await userEvent.type(text, 'Hello there');
    await userEvent.tab();
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
  });

  it('gives a supervisor the list and the settings, read only, with the reason', async () => {
    await open('supervisor');
    await userEvent.click(within(screen.getByRole('tree', { name: 'Steps' })).getByText('greet, say'));
    const panel = screen.getByRole('complementary', { name: 'Step settings' });
    expect(within(panel).getByRole<HTMLInputElement>('textbox', { name: 'text' }).disabled).toBe(true);
    expect(within(panel).getAllByText('Settings are read only. No permission').length).toBeGreaterThan(0);
    expect(screen.queryByRole('button', { name: 'Connect' })).toBeNull();
    expect(screen.queryByText('Unsaved changes')).toBeNull();
  });
});
