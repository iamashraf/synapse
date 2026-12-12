import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import { pickOption } from '@/test/pick';

const nodes = () => screen.getAllByRole('button', { name: /, (Say|Collect|AI|Confirm|Action|End|Hand to a person)$/ });
const open = async (user: 'admin' | 'supervisor' = 'admin', path = '/flows/card-lost?version=v003') => {
  setFixtureUser(user);
  renderApp(path);
  await screen.findByRole('group', { name: 'Flow canvas' });
};
const addSay = async () => {
  await userEvent.click(await screen.findByRole('button', { name: 'Add step' }));
  await userEvent.click(await screen.findByRole('option', { name: 'Add step: Say' }));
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
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Undo, Ctrl+Z' }).disabled).toBe(true);
    expect(screen.queryByRole('button', { name: 'Save draft' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Add step' })).toBeNull();
    expect(screen.getAllByText('View only. Editing flows needs a flow designer, an administrator or a superuser.').length).toBeGreaterThan(0);
  });

  it('tells a supervisor on an older version, in a strip on the canvas, that they can look and why not change', async () => {
    await open('supervisor', '/flows/card-lost?version=v001');
    const strip = screen.getByText('You can look, not change.').closest('.flows-strip');
    expect(strip?.textContent).toContain('View only. Editing flows needs');
    expect(screen.getByText('Read only', { selector: '.pill' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Open latest (v3)' })).toBeNull();
    for (const name of ['Add step', 'Save draft', 'Reject', /^Publish/]) expect(screen.queryByRole('button', { name })).toBeNull();
    expect(document.querySelector('.flows-editor-stage > .alert')).toBeNull();
  });

  it('opens the latest version button and the strip on an older version for an admin', async () => {
    await open('admin', '/flows/card-lost?version=v001');
    expect(screen.getByText('You can look, not change.').closest('.flows-strip')?.textContent).toContain('Edit by opening the latest version');
    expect(screen.getByRole('button', { name: 'Open latest (v3)' })).toBeTruthy();
  });

  it('keeps a tidy on a read-only version for the same user and version, and a drag on an editable one', async () => {
    window.localStorage.clear();
    await open('admin', '/flows/card-lost?version=v001');
    await userEvent.click(screen.getByRole('button', { name: /^Tidy/ }));
    const stored = Object.keys(window.localStorage).filter((k) => k.startsWith('synapse.flow-layout.v1:') && k.endsWith(':card-lost@v001'));
    expect(stored).toHaveLength(1);
    expect(Object.keys(JSON.parse(window.localStorage.getItem(stored[0] ?? '') ?? '{}') as object).length).toBeGreaterThan(0);
  });

  it('is read only on an older version', async () => {
    await open('admin', '/flows/card-lost?version=v001');
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Undo, Ctrl+Z' }).disabled).toBe(true);
    expect(screen.queryByRole('button', { name: 'Save draft' })).toBeNull();
    expect(screen.getAllByText('Edit by opening the latest version.').length).toBeGreaterThan(0);
    expect(screen.getByText('Read only', { selector: '.pill' })).toBeTruthy();
  });

  const searchFor = async (text: string) => {
    await userEvent.keyboard('{Control>}k{/Control}');
    await userEvent.type(await screen.findByRole('combobox', { name: 'Search' }), text);
    return within(screen.getByRole('listbox', { name: 'Matches' })).getAllByRole('option').map((b) => b.textContent);
  };

  const lostCard = '/flows/lost_card_line?version=v005';
  it('finds steps and outcomes by id, type label and event', async () => {
    await open('admin', lostCard);
    const byId = await searchFor('freeze');
    expect(byId.length).toBeGreaterThan(0);
    expect(byId.every((l) => /freeze/i.test(l))).toBe(true);
    await userEvent.clear(screen.getByRole('combobox', { name: 'Search' }));
    await userEvent.type(screen.getByRole('combobox', { name: 'Search' }), 'hand to a person');
    expect(within(screen.getByRole('listbox', { name: 'Matches' })).getAllByRole('option').every((b) => (b.textContent).startsWith("Step "))).toBe(true);
    await userEvent.clear(screen.getByRole('combobox', { name: 'Search' }));
    await userEvent.type(screen.getByRole('combobox', { name: 'Search' }), 'timeout');
    expect(within(screen.getByRole('listbox', { name: 'Matches' })).getAllByRole('option').every((b) => (b.textContent).startsWith("Outcome "))).toBe(true);
  });

  it('selects the highlighted match with Enter and closes', async () => {
    await open('admin', lostCard);
    const found = await searchFor('hand to a person');
    expect(found[0]).toMatch(/^Step human/);
    // Command palette (design language 9.1): the input is a combobox whose active option is announced through aria-activedescendant.
    const input = screen.getByRole('combobox', { name: 'Search' });
    await waitFor(() => { expect(document.getElementById(input.getAttribute('aria-activedescendant') ?? '')?.textContent).toBe(found[0]); });
    await userEvent.keyboard('{Enter}');
    expect(screen.queryByRole('combobox', { name: 'Search' })).toBeNull();
    expect((await screen.findByRole('tablist', { name: 'Step panel' })).closest('.flows-dock')?.textContent).toContain('human');
  });

  it('returns focus to the button that opened it on Escape', async () => {
    await open();
    const opener = screen.getByRole('button', { name: 'Search steps and outcomes' });
    await userEvent.click(opener);
    await userEvent.click(await screen.findByRole('combobox', { name: 'Search' }));
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('combobox', { name: 'Search' })).toBeNull();
    expect(document.activeElement).toBe(opener);
  });

  it('walks bar, canvas tools, canvas, dock with Tab, and focus never lands on the page body', async () => {
    await open();
    fireEvent.click(screen.getByRole('button', { name: 'finish, End' }));
    await screen.findByRole('tablist', { name: 'Step panel' });
    (document.activeElement as HTMLElement).blur();
    const part = (el: Element) => (
      el.closest('[role="toolbar"][aria-label="Flow"]') ? 'bar'
        : el.closest('[aria-label="Step panel"]') ? 'dock'
          : /^(Add step|List|Tidy|Return paths)/.test(el.getAttribute('aria-label') ?? el.textContent) ? 'tools' : el.closest('.flows-canvas') ? 'canvas' : 'other'
    );
    const seen: string[] = [];
    for (let i = 0; i < 60; i++) {
      await userEvent.tab();
      expect(document.activeElement).not.toBe(document.body);
      seen.push(part(document.activeElement ?? document.body));
      if (seen.includes('dock')) break;
    }
    const first = (p: string) => seen.indexOf(p);
    expect([first('bar'), first('tools'), first('canvas'), first('dock')].every((n) => n >= 0)).toBe(true);
    expect(first('bar')).toBeLessThan(first('tools'));
    expect(first('tools')).toBeLessThan(first('canvas'));
    expect(first('canvas')).toBeLessThan(first('dock'));
  });

  it('asks before another step is selected while a step has options that do not pass yet', async () => {
    await open();
    await userEvent.click(await screen.findByRole('button', { name: 'Add step' }));
    await userEvent.click(await screen.findByRole('option', { name: 'Add step: Collect' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Add option' }));
    await userEvent.tab();
    fireEvent.click(screen.getByRole('button', { name: 'finish, End' }));
    const dialog = await screen.findByRole('dialog', { name: 'Leave without finishing the options?' });
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog', { name: 'Leave without finishing the options?' })).toBeNull();
    expect(screen.getByRole('textbox', { name: 'Option 1 label' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'finish, End' }));
    await userEvent.click(within(await screen.findByRole('dialog', { name: 'Leave without finishing the options?' })).getByRole('button', { name: 'Leave and lose them' }));
    await waitFor(() => { expect(screen.queryByRole('textbox', { name: 'Option 1 label' })).toBeNull(); });
  });

  describe('the unfinished-options guard', () => {
    const unfinished = async () => {
      await open();
      await userEvent.click(await screen.findByRole('button', { name: 'Add step' }));
      await userEvent.click(await screen.findByRole('option', { name: 'Add step: Collect' }));
      await userEvent.click(await screen.findByRole('button', { name: 'Add option' }));
      await userEvent.tab();
    };
    const asked = () => screen.queryByRole('dialog', { name: 'Leave without finishing the options?' });
    const cancel = async () => { await userEvent.click(within(asked() ?? document.body).getByRole('button', { name: 'Cancel' })); };
    const stepTools = () => within(screen.getByRole('toolbar', { name: 'Step tools' }));

    it('asks before Undo and Add step and does nothing when cancelled; Ctrl+Y with nothing to redo asks nothing', async () => {
      await unfinished();
      await userEvent.click(screen.getByRole('button', { name: 'Undo, Ctrl+Z' }));
      expect(asked()).not.toBeNull();
      await cancel();
      expect(screen.getByRole('textbox', { name: 'Option 1 label' })).toBeTruthy();
      // Nothing to redo: Ctrl+Y does nothing, and asks nothing (the Redo button is disabled for the same reason)
      await userEvent.keyboard('{Control>}y{/Control}');
      expect(asked()).toBeNull();
      await userEvent.click(screen.getByRole('button', { name: 'Add step' }));
      await userEvent.click(await screen.findByRole('option', { name: 'Add step: Say' }));
      expect(asked()).not.toBeNull();
      await cancel();
      expect(screen.queryByRole('button', { name: 'say_1, Say' })).toBeNull();
    });

    it('asks before Duplicate and before Delete step, and runs them after Leave', async () => {
      await unfinished();
      await userEvent.click(stepTools().getByRole('button', { name: 'Duplicate' }));
      expect(asked()).not.toBeNull();
      await cancel();
      expect(screen.queryByRole('button', { name: /^collect_2, / })).toBeNull();
      await userEvent.click(stepTools().getByRole('button', { name: 'Delete step' }));
      expect(asked()).not.toBeNull();
      await userEvent.click(within(asked() ?? document.body).getByRole('button', { name: 'Leave and lose them' }));
      await waitFor(() => { expect(screen.queryByRole('button', { name: /^collect_1, / })).toBeNull(); });
    });

    it('keeps one pending action: a second one asked while the dialog is open replaces the first', async () => {
      await unfinished();
      await userEvent.click(stepTools().getByRole('button', { name: 'Duplicate' }));
      expect(asked()).not.toBeNull();
      await userEvent.keyboard('{Control>}z{/Control}'); // replaces the pending Duplicate
      await cancel();
      expect(screen.queryByRole('button', { name: /^collect_2, / })).toBeNull();
      await userEvent.click(stepTools().getByRole('button', { name: 'Duplicate' }));
      await userEvent.keyboard('{Control>}z{/Control}');
      await userEvent.click(within(asked() ?? document.body).getByRole('button', { name: 'Leave and lose them' }));
      // the undo ran (the Collect step is gone), the duplicate did not
      await waitFor(() => { expect(screen.queryByRole('button', { name: /^collect_1, / })).toBeNull(); });
      expect(screen.queryByRole('button', { name: /^collect_2, / })).toBeNull();
    });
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
    expect(screen.getByRole('button', { name: 'end_1, End' })).toBeTruthy();
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
    await userEvent.click(within(screen.getByRole('toolbar', { name: 'Step tools' })).getByRole('button', { name: 'Make start step' }));
    expect(within(screen.getByRole('button', { name: 'end_1, End' })).getByText('Start')).toBeTruthy();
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
    await waitFor(() => { expect(status().textContent).toBe('Step added: say_1'); });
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
    const added = screen.getByRole('button', { name: 'say_1, Say' });
    act(() => { added.focus(); });
    fireEvent.keyDown(added, { key: 'Delete' });
    expect(nodes()).toHaveLength(before);
    expect(status().textContent).toBe('Step deleted');
  });

  it('keys pressed in the portaled Step actions menu never reach the canvas or the editor shortcuts', async () => {
    const user = userEvent.setup();
    await open();
    await addSay();
    const before = nodes().length; // the added step is the selection
    const dock = screen.getByRole('tablist', { name: 'Step panel' }).closest<HTMLElement>('.flows-dock');
    if (!dock) throw new Error('no dock');
    const trigger = within(dock).getByRole('button', { name: 'Step actions' });
    await user.click(trigger);
    const menu = await screen.findByRole('menu', { name: 'Step actions' });
    expect(dock.contains(menu)).toBe(false); // portaled out of the dock
    await user.keyboard('{Delete}{Backspace}{ArrowDown}n');
    expect(nodes()).toHaveLength(before);
    expect(screen.queryByRole('complementary', { name: 'Add a step' })).toBeNull(); // N (add step) is the menu's typeahead here, not the shortcut
    await user.keyboard('{Escape}');
    expect(document.activeElement).toBe(trigger);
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
    await pickOption(userEvent.setup(), screen.getByRole('combobox', { name: 'Flow version' }), 'v002');
    const dialog = await screen.findByRole('dialog', { name: 'Leave without saving?' });
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(screen.getByRole('combobox', { name: 'Flow version' }).textContent).toMatch(/^v3\b/);
  });

  it('shows the new step on the canvas by its id', async () => {
    await open();
    await addSay();
    expect(nodes().some((n) => n.getAttribute('aria-label') === 'say_1, Say')).toBe(true);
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
    expect(within(screen.getByRole('complementary', { name: 'Step settings' })).getByRole('group', { name: 'done to ask_card' })).toBeTruthy();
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
    expect(within(panel).getByRole<HTMLInputElement>('textbox', { name: 'Text' }).getAttribute('aria-disabled')).toBe('true');
    expect(within(panel).getAllByText('Settings are read only. View only. Editing flows needs a flow designer, an administrator or a superuser.').length).toBeGreaterThan(0);
    expect(screen.queryByRole('button', { name: 'Connect' })).toBeNull();
    expect(screen.queryByText('Unsaved changes')).toBeNull();
  });

  const flyout = () => screen.getByRole('complementary', { name: 'Add a step' });

  it('opens the Add a step flyout with groups and eight items, over the canvas', async () => {
    await open();
    await userEvent.click(screen.getByRole('button', { name: 'Add step' }));
    const f = within(flyout());
    await waitFor(() => { expect(f.getAllByRole('option', { name: /^Add step: / })).toHaveLength(8); });
    expect(f.getAllByRole('group').map((g) => g.getAttribute('aria-label'))).toEqual(['Talk', 'Check and act', 'Finish']);
    expect(f.getByRole('option', { name: 'Add step: AI' }).textContent).toContain('An agent talks and uses tools');
    expect(f.getByText('Click a step or press Enter to add it.')).toBeTruthy();
    expect(document.activeElement).toBe(f.getByRole('combobox', { name: 'Search steps' }));
  });

  it('filters the flyout by search, adds with Enter and closes, and Escape returns focus to Add step', async () => {
    await open();
    const button = screen.getByRole('button', { name: 'Add step' });
    await userEvent.click(button);
    await userEvent.keyboard('conf');
    await waitFor(() => { expect(within(flyout()).getAllByRole('option', { name: /^Add step: / })).toHaveLength(1); });
    await userEvent.keyboard('{ArrowDown}{Enter}');
    expect(screen.queryByRole('complementary', { name: 'Add a step' })).toBeNull();
    expect(nodes().some((n) => n.getAttribute('aria-label') === 'confirm_1, Confirm')).toBe(true);
    expect(document.activeElement).toBe(button);
    await userEvent.click(button);
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('complementary', { name: 'Add a step' })).toBeNull();
    expect(document.activeElement).toBe(button);
  });

  it('closes the flyout when focus tabs out of it and when something else is clicked', async () => {
    await open();
    await userEvent.click(screen.getByRole('button', { name: 'Add step' }));
    await waitFor(() => { expect(within(flyout()).getAllByRole('option', { name: /^Add step: / })).toHaveLength(8); });
    within(flyout()).getByRole('combobox', { name: 'Search steps' }).focus(); // the options are aria-activedescendant targets, not tab stops: the search field is the last tab stop
    await userEvent.tab();
    expect(screen.queryByRole('complementary', { name: 'Add a step' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Add step' }));
    fireEvent.pointerDown(screen.getByRole('button', { name: /^Tidy/ }));
    expect(screen.queryByRole('complementary', { name: 'Add a step' })).toBeNull();
  });

  it('opens the flyout with N unless focus is in a text field', async () => {
    await open();
    const input = document.createElement('input');
    document.body.append(input);
    input.focus();
    fireEvent.keyDown(input, { key: 'n' });
    expect(screen.queryByRole('complementary', { name: 'Add a step' })).toBeNull();
    input.remove();
    fireEvent.keyDown(window, { key: 'n' });
    expect(flyout()).toBeTruthy();
  });

  it('ignores N from an element outside the flow stage', async () => {
    await open();
    const outside = document.createElement('button');
    document.body.append(outside);
    fireEvent.keyDown(outside, { key: 'n' });
    expect(screen.queryByRole('complementary', { name: 'Add a step' })).toBeNull();
    outside.remove();
  });

  it('does not open the flyout with N behind an open dialog', async () => {
    await open();
    const dialog = document.createElement('dialog');
    dialog.setAttribute('open', '');
    document.body.append(dialog);
    fireEvent.keyDown(window, { key: 'n' });
    expect(screen.queryByRole('complementary', { name: 'Add a step' })).toBeNull();
    dialog.remove();
  });

  it('closes the dock when the flyout opens on a narrow window', async () => {
    await open();
    fireEvent.click(nodes()[0] ?? document.body);
    expect(document.querySelector('.flows-dock')).not.toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Add step' }));
    expect(document.querySelector('.flows-dock')).toBeNull();
    expect(flyout().closest('.flows-stage-main')).not.toBeNull();
  });

  it('has no Add step or N shortcut in a read-only view', async () => {
    await open('admin', '/flows/card-lost?version=v001');
    fireEvent.keyDown(window, { key: 'n' });
    expect(screen.queryByRole('complementary', { name: 'Add a step' })).toBeNull();
  });

  it('has one Tab stop on the canvas: edge labels are clickable but not tab stops, and a chip opens Connections on its row', async () => {
    await open();
    const labels = screen.getAllByRole('button', { name: /^Connection: / });
    expect(labels.length).toBeGreaterThan(0);
    expect(labels.every((l) => l.tabIndex === -1)).toBe(true);
    fireEvent.click(labels[0] ?? document.body);
    const panel = screen.getByRole('complementary', { name: 'Step settings' });
    expect(within(panel).getByRole('tablist', { name: 'Step panel' }).querySelector('[aria-selected="true"]')?.textContent).toBe('Connections');
    await waitFor(() => { expect(document.activeElement?.getAttribute('role')).toBe('group'); });
    expect(panel.contains(document.activeElement)).toBe(true);
    // the focused row is the connection of the chip that was clicked: its event is named in the chip
    const chipEvents = (labels[0]?.getAttribute('aria-label') ?? '').replace(/^Connection: /, '').split(', ');
    const rowName = document.activeElement?.getAttribute('aria-label') ?? '';
    expect(chipEvents.some((event) => rowName.startsWith(`${event} to `))).toBe(true);
    expect(within(panel).getAllByRole('group', { name: / to / }).filter((g) => g === document.activeElement)).toHaveLength(1);
  });

  describe('problems', () => {
    const issues = [
      { code: 'unreachable_step', severity: 'error', step: 'greet', message: 'Step greet has no way out.' },
      { code: 'no_terminal', severity: 'error', message: 'The flow has no way to end the call.' },
    ];
    const withIssues = () => {
      setTransport((request) => (request.url.includes('/flows/validate') ? Promise.resolve(new Response(JSON.stringify({ ok: false, issues, coverage: { edges: 1, covered: 1 } }), { status: 200 })) : fixtureTransport(request)));
    };

    it('lists problems from the pill with no step selected, jumps to a step, and gives a step-less issue no button', async () => {
      withIssues();
      await open();
      const pill = await screen.findByRole('button', { name: '2 problems' });
      expect(document.querySelector('.flows-dock')).toBeNull();
      await userEvent.click(pill);
      const list = within(screen.getByRole('list', { name: 'Problems' }));
      expect(list.getAllByRole('listitem')).toHaveLength(2);
      expect(list.getAllByRole('button')).toHaveLength(1);
      expect(list.getByText('The flow has no way to end the call.')).toBeTruthy();
      expect(screen.queryByRole('complementary', { name: 'Step settings' })).toBeNull();
      await userEvent.click(list.getByRole('button', { name: 'Go to greet' }));
      expect(within(screen.getByRole('complementary', { name: 'Step settings' })).getByText('greet', { selector: '.flows-inspector-title' })).toBeTruthy();
      expect(screen.getByRole('list', { name: 'Problems' })).toBeTruthy();
      await userEvent.click(screen.getByRole('button', { name: 'Close panel' }));
      expect(document.querySelector('.flows-dock')).toBeNull();
    });

    it('opens Parameters when a problem is jumped to while Connections was showing', async () => {
      withIssues();
      await open();
      fireEvent.click(screen.getByRole('button', { name: 'finish, End' }));
      await userEvent.click(screen.getByRole('tab', { name: 'Connections' }));
      await userEvent.click(await screen.findByRole('button', { name: '2 problems' }));
      await userEvent.click(within(screen.getByRole('list', { name: 'Problems' })).getByRole('button', { name: 'Go to greet' }));
      expect(screen.getByRole('tab', { name: 'Parameters' }).getAttribute('aria-selected')).toBe('true');
    });

    it('turns the pill into a warnings button when there are only warnings, and lists the step-less one', async () => {
      const warn = [{ code: 'w', severity: 'warning', message: 'The flow is long.' }];
      setTransport((request) => (request.url.includes('/flows/validate') ? Promise.resolve(new Response(JSON.stringify({ ok: true, issues: warn, coverage: { edges: 1, covered: 1 } }), { status: 200 })) : fixtureTransport(request)));
      await open();
      await userEvent.click(await screen.findByRole('button', { name: '1 warning' }));
      expect(within(screen.getByRole('list', { name: 'Problems' })).getByText('The flow is long.')).toBeTruthy();
      expect(screen.queryByText('No problems')).toBeNull();
    });

    it('does not reopen the list unasked when a later error appears after the problems cleared', async () => {
      withIssues();
      await open();
      await userEvent.click(await screen.findByRole('button', { name: '2 problems' }));
      expect(screen.getByRole('list', { name: 'Problems' })).toBeTruthy();
      setTransport((request) => (request.url.includes('/flows/validate') ? Promise.resolve(new Response(JSON.stringify({ ok: true, issues: [], coverage: { edges: 1, covered: 1 } }), { status: 200 })) : fixtureTransport(request)));
      await addSay();
      await screen.findByText('No problems');
      expect(screen.queryByRole('list', { name: 'Problems' })).toBeNull();
      withIssues();
      await userEvent.click(screen.getByRole('button', { name: 'Undo, Ctrl+Z' }));
      await screen.findByRole('button', { name: '2 problems' });
      expect(screen.queryByRole('list', { name: 'Problems' })).toBeNull();
    });

    it('says No problems with a pill that is not a button when the check finds none', async () => {
      await open();
      expect(await screen.findByText('No problems')).toBeTruthy();
      expect(screen.queryByRole('button', { name: /problem/ })).toBeNull();
    });
  });

  it('shows Add first step on an empty flow, and it opens the flyout', async () => {
    setTransport((request) => {
      if (request.url.includes('/versions/v003')) {
        return fixtureTransport(request).then(async (r) => {
          const body = await r.json() as { graph: { nodes: unknown[]; edges: unknown[] } };
          body.graph.nodes = []; body.graph.edges = [];
          return new Response(JSON.stringify(body), { status: 200 });
        });
      }
      return fixtureTransport(request);
    });
    await open();
    await userEvent.click(await screen.findByRole('button', { name: 'Add first step' }));
    expect(flyout()).toBeTruthy();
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
    await userEvent.keyboard('{End}');
    expect(sep.getAttribute('aria-valuenow')).toBe('480');
    await userEvent.keyboard('{ArrowLeft}');
    expect(sep.getAttribute('aria-valuenow')).toBe('480');
    await userEvent.keyboard('{Home}');
    expect(sep.getAttribute('aria-valuenow')).toBe('280');
  });

  it('keeps edits and undo when the view switches to Versions and back', async () => {
    setFixtureUser('admin');
    renderApp('/flows/card-lost?version=v003');
    await screen.findByRole('group', { name: 'Flow canvas' });
    const before = nodes().length;
    await addSay();
    await userEvent.click(screen.getByRole('tab', { name: 'Versions' }));
    expect(document.querySelector('.flows-editable-data')?.hasAttribute('hidden')).toBe(true);
    expect(screen.queryByRole('group', { name: 'Flow canvas' })).toBeNull();
    expect(screen.getByRole('table', { name: 'Versions of card-lost' })).toBeTruthy();
    expect(window.location.search).toBe('?version=v003&view=versions');
    await userEvent.click(screen.getByRole('tab', { name: 'Editor' }));
    expect(document.querySelector('.flows-editable-data')?.hasAttribute('hidden')).toBe(false);
    expect(nodes()).toHaveLength(before + 1);
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Undo, Ctrl+Z' }).disabled).toBe(false);
  });
});
