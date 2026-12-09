import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { fixtureCatalogue, fixtureFlowVersion } from '@/api/fixtures/data';
import { lostCardV4, lostCardV5 } from '@/api/fixtures/lostCardLine';
import { diffMarks } from '../diff';
import { FlowCanvas, type CanvasSelection } from './index';

const v = (name: string, version: string) => {
  const found = fixtureFlowVersion(name, version);
  if (!found) throw new Error('no fixture');
  return found;
};
const none: CanvasSelection = { kind: null, id: null };

function show(extra: Partial<Parameters<typeof FlowCanvas>[0]> = {}, name = 'card-lost', version = 'v002') {
  const found = v(name, version);
  const onSelect = vi.fn();
  render(<FlowCanvas graph={found.graph} layout={found.layout} catalogue={fixtureCatalogue} readOnly selection={none} onSelect={onSelect} {...extra} />);
  return onSelect;
}

describe('FlowCanvas', () => {
  it('renders every step and every edge label from the fixture, in a named group', () => {
    show();
    const group = screen.getByRole('group', { name: 'Flow canvas' });
    expect(within(group).getAllByRole('button', { name: /, (Say|Collect|AI|Confirm|Action|End|Hand to a person)$/ })).toHaveLength(8);
    // two done chips; the third done goes into the shared exit finish, a badge
    expect(within(group).getAllByText('done').length).toBe(2);
    expect(within(group).getAllByRole('button', { name: /^Leaves to finish: / }).length).toBeGreaterThan(0);
    expect(within(group).getByText('yes')).toBeTruthy();
    // handoff is a shared exit: ask_card's failed (which says sorry-again) is a badge on ask_card, not a line.
    expect(within(group).getAllByRole('button', { name: 'Leaves to handoff: failed' })).toHaveLength(2);
  });

  it('names a step "<label>, <type>" and selects it by click and by Enter', async () => {
    const onSelect = show();
    const node = screen.getByRole('button', { name: 'finish, End' });
    expect(node.tabIndex).toBe(-1); // not the tab stop (that is the start), but focusable
    // fireEvent: user-event's mousedown has no `view`, which d3-zoom's pan handler reads in jsdom.
    fireEvent.click(node);
    expect(onSelect).toHaveBeenLastCalledWith({ kind: 'node', id: 'finish' });
    onSelect.mockClear();
    node.focus();
    await userEvent.keyboard('{Enter}');
    expect(onSelect).toHaveBeenCalledWith({ kind: 'node', id: 'finish' });
  });

  it('selects an edge by its label', async () => {
    const onSelect = show();
    await userEvent.click(screen.getByText('yes'));
    expect(onSelect).toHaveBeenCalledWith({ kind: 'edge', id: 'confirm_block:yes:block' });
  });

  it('marks the selected step', () => {
    show({ selection: { kind: 'node', id: 'block' } });
    expect(screen.getByRole('button', { name: 'block, Action' }).getAttribute('aria-pressed')).toBe('true');
  });

  it('marks the current step with aria-current and the path nodes and edges', () => {
    show({
      current: 'ask_card',
      path: [{ step: 'greet', event: 'done', at: 't1' }, { step: 'ask_card', event: 'collected', at: 't2' }],
    });
    const current = screen.getAllByRole('button', { current: 'step' });
    expect(current).toHaveLength(1);
    expect(current[0]?.getAttribute('aria-label')).toBe('ask_card, Collect');
    expect(document.querySelectorAll('.flows-canvas-node.is-path')).toHaveLength(2);
    expect(document.querySelectorAll('.flows-canvas-edge-label.is-path')).toHaveLength(1);
    expect(document.querySelectorAll('.flows-canvas-edge.is-path')).toHaveLength(1);
  });

  it('tags only the current step with "Now", so current and selected differ by more than colour', () => {
    show({ current: 'ask_card', selection: { kind: 'node', id: 'greet' } });
    const nodes = document.querySelectorAll('.flows-canvas-node');
    const tagged = [...nodes].filter((node) => within(node as HTMLElement).queryByText('Now'));
    expect(tagged).toHaveLength(1);
    expect(tagged[0]?.getAttribute('aria-current')).toBe('step');
    expect(document.querySelector('.flows-canvas-node.is-selected')?.textContent).not.toContain('Now');
  });

  it('shows an issue as a badge with text for a screen reader', () => {
    show({ issues: { block: [{ severity: 'warning', message: 'Needs a guard' }] } });
    const node = screen.getByRole('button', { name: 'block, Action' });
    expect(within(node).getByText('warning: Needs a guard')).toBeTruthy();
    expect(node.className).toContain('has-warning');
  });

  it('has zoom and fit controls with names', () => {
    show();
    const tools = screen.getByRole('toolbar', { name: 'Zoom' });
    for (const name of ['Zoom in', 'Zoom out', 'Fit to view']) fireEvent.click(within(tools).getByRole('button', { name }));
  });

  it('renders the 40-step chain without error', () => {
    show({}, 'branch-hours', 'v001');
    expect(screen.getAllByRole('button', { name: /, (Say|Collect|End)$/ })).toHaveLength(40);
  });

  describe('lost_card_line v5', () => {
    const v5 = (extra: Partial<Parameters<typeof FlowCanvas>[0]> = {}) => {
      const onSelect = vi.fn();
      render(<FlowCanvas graph={lostCardV5} layout={null} catalogue={fixtureCatalogue} readOnly={false} selection={none} onSelect={onSelect} {...extra} />);
      return onSelect;
    };
    const stubs = () => [...document.querySelectorAll('.flows-canvas-stub')];

    it('draws 7 cards with a summary line and a Start tag', () => {
      v5();
      expect(screen.getAllByRole('button', { name: /, (AI|Confirm|Action|Hand to a person|End)$/ })).toHaveLength(7);
      expect(within(screen.getByRole('button', { name: 'lost_card, AI' })).getByText('Lost card')).toBeTruthy();
      expect(within(screen.getByRole('button', { name: 'front, AI' })).getByText('Start')).toBeTruthy();
      expect(within(screen.getByRole('button', { name: 'lost_card, AI' })).queryByText('Start')).toBeNull();
    });

    it('draws 4 chips, 4 exit badges and 4 ways back (one counted); return paths only when asked', () => {
      v5();
      expect(screen.getAllByRole('button', { name: /^Connection: / })).toHaveLength(4);
      // Into human and bye (shared exits) the lines become badges in the source cards, named in full.
      const badges = screen.getAllByRole('button', { name: /^Leaves to (human|bye): / });
      expect(badges.map((b) => b.getAttribute('aria-label')).sort()).toEqual(['Leaves to bye: timeout, max_turns', 'Leaves to bye: timeout, max_turns', 'Leaves to human: handoff_human', 'Leaves to human: handoff_human']);
      expect(screen.getAllByText('Shared exit for 2 steps').map((note) => note.closest('.flows-canvas-step')?.querySelector('.flows-canvas-node')?.getAttribute('aria-label')).sort()).toEqual(['bye, End', 'human, Hand to a person']);
      // An icon chip: its event only names where it goes; the names are its accessible name and tooltip.
      const chip = screen.getByRole('button', { name: 'Connection: handoff_lost_card' });
      expect(chip.textContent).toBe('');
      expect(document.getElementById(chip.getAttribute('aria-describedby') ?? '')?.textContent).toBe('handoff_lost_card');
      expect(stubs()).toHaveLength(4);
      expect(screen.getByRole('button', { name: '1 way back: front (handoff_front_door)' }).textContent).toBe('1');
      for (const stub of stubs().filter((s) => !s.classList.contains('is-count'))) expect(stub.textContent).toMatch(/^lost_card /);
      expect(document.querySelectorAll('.flows-canvas-return')).toHaveLength(0);
    });

    it('selects the connection from an exit badge, without selecting the card', () => {
      const onSelect = v5();
      fireEvent.click(screen.getAllByRole('button', { name: 'Leaves to bye: timeout, max_turns' })[0] ?? document.body);
      expect(onSelect).toHaveBeenCalledTimes(1);
      expect(onSelect).toHaveBeenLastCalledWith({ kind: 'edge', id: 'front:timeout:bye' });
    });

    it('keeps one Tab stop: Tab from a card walks its own chips, way back and badges, then leaves; Shift+Tab walks back', () => {
      v5({ tools: <button type="button">List</button> });
      const items = [...document.querySelectorAll<HTMLElement>('.flows-canvas-edge-label, .flows-canvas-stub, .flows-canvas-exit')];
      expect(items.every((el) => el.tabIndex === -1)).toBe(true);
      const card = screen.getByRole('button', { name: 'lost_card, AI' });
      card.focus();
      const seen: (string | null)[] = [];
      for (let i = 0; i < 6; i += 1) {
        fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Tab' });
        seen.push(document.activeElement?.getAttribute('aria-label') ?? document.activeElement?.textContent ?? null);
      }
      // lost_card: its 2 chips and its counted way back (DOM order), then its 2 exit badges; the 6th Tab leaves the cards
      expect(seen.slice(0, 3).filter((x) => x?.startsWith('Connection: '))).toHaveLength(2);
      expect(seen.slice(0, 3)).toContain('1 way back: front (handoff_front_door)');
      expect(seen.slice(3, 5)).toEqual(['Leaves to human: handoff_human', 'Leaves to bye: timeout, max_turns']);
      expect(document.activeElement?.closest('.react-flow__node')).toBeNull();
      document.querySelector<HTMLElement>('.flows-canvas-exit[data-from="lost_card"][aria-label^="Leaves to bye"]')?.focus();
      fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Tab', shiftKey: true });
      expect(document.activeElement?.getAttribute('aria-label')).toBe('Leaves to human: handoff_human');
    });

    it('marks a taken connection into a shared exit on its badge', () => {
      v5({ path: [{ step: 'front', event: 'handoff_human', at: 't1' }, { step: 'human', event: '', at: 't2' }] });
      expect(screen.getAllByRole('button', { name: 'Leaves to human: handoff_human' }).filter((b) => b.classList.contains('is-path'))).toHaveLength(1);
    });

    it('lights the stubs that point at the selected step, and draws their curve while one is hovered or focused', () => {
      v5({ selection: { kind: 'node', id: 'lost_card' } });
      const lit = stubs().filter((s) => s.classList.contains('is-on'));
      expect(lit).toHaveLength(3); // freeze_confirm, freeze and order_confirm go back to lost_card
      expect(lit.every((s) => s.textContent.startsWith('lost_card '))).toBe(true);
      // the counted chip above lost_card goes back to front, so it is not lit
      expect(document.querySelectorAll('.flows-canvas-return')).toHaveLength(0);
      const stub = screen.getAllByRole('button', { name: /^Goes back to lost_card/ })[0];
      fireEvent.focus(stub ?? document.body);
      expect(document.querySelectorAll('.flows-canvas-return').length).toBeGreaterThan(0);
      fireEvent.blur(stub ?? document.body);
      expect(document.querySelectorAll('.flows-canvas-return')).toHaveLength(0);
    });

    it('puts the step toolbar at a place worked out from what is around the card: a left offset in px and a lift', () => {
      render(<FlowCanvas graph={lostCardV5} layout={null} catalogue={fixtureCatalogue} readOnly={false} selection={{ kind: 'node', id: 'human' }} onSelect={() => undefined} />);
      const bar = screen.getByRole('toolbar', { name: 'Step tools' });
      expect(bar.style.left).toMatch(/^-?\d+(\.\d+)?px$/);
      expect(bar.style.top).toMatch(/^-?\d+(\.\d+)?px$/);
    });

    it('draws the 4 return paths with showReturns', () => {
      v5({ showReturns: true });
      expect(document.querySelectorAll('.flows-canvas-return')).toHaveLength(4);
    });

    it('selects the first edge of a bundle from its chip', () => {
      const onSelect = v5();
      fireEvent.click(screen.getByRole('button', { name: 'Connection: confirm_request_freeze' }));
      expect(onSelect).toHaveBeenLastCalledWith({ kind: 'edge', id: 'lost_card:confirm_request_freeze:freeze_confirm' });
    });

    it('draws 8 attachments, none focusable, state-changing ones marked by more than colour', () => {
      v5();
      const all = [...document.querySelectorAll<HTMLElement>('.flows-canvas-attach')];
      expect(all).toHaveLength(8);
      for (const a of all) expect(a.matches('button, [tabindex], a, input') || a.querySelector('button, [tabindex], a, input') !== null).toBe(false);
      const changing = all.filter((a) => a.classList.contains('is-state-changing'));
      expect(changing).toHaveLength(2);
      for (const a of changing) {
        expect(within(a).getByText('changes data')).toBeTruthy();
        expect(a.querySelector('.flows-canvas-attach-mark')).not.toBeNull();
      }
    });

    it('marks the call path on chips and draws a taken return solid with returns off', () => {
      v5({ path: [{ step: 'front', event: 'handoff_lost_card', at: 't1' }, { step: 'lost_card', event: 'confirm_request_freeze', at: 't2' }, { step: 'freeze_confirm', event: 'no', at: 't3' }, { step: 'lost_card', event: '', at: 't4' }] });
      expect(screen.getAllByRole('button', { name: /^Connection: / }).filter((c) => c.classList.contains('is-path')).map((c) => c.getAttribute('aria-label'))).toEqual(['Connection: handoff_lost_card', 'Connection: confirm_request_freeze']);
      const returns = [...document.querySelectorAll('.flows-canvas-return')];
      expect(returns).toHaveLength(1);
      expect(returns[0]?.classList.contains('is-path')).toBe(true);
    });

    it('gives the selected step a toolbar when editable, none when read only', () => {
      const actions = { onDuplicate: vi.fn(), onDelete: vi.fn(), onMakeStart: vi.fn() };
      v5({ selection: { kind: 'node', id: 'lost_card' }, ...actions });
      for (const name of ['Duplicate', 'Delete step', 'Make start step']) fireEvent.click(screen.getByRole('button', { name }));
      for (const act of Object.values(actions)) expect(act).toHaveBeenCalledOnce();
      cleanup();
      v5({ selection: { kind: 'node', id: 'lost_card' }, readOnly: true, ...actions });
      for (const name of ['Duplicate', 'Delete step', 'Make start step']) expect(screen.queryByRole('button', { name })).toBeNull();
    });

    it('has a zoom readout, Tidy and a Return paths toggle', () => {
      const onTidy = vi.fn();
      const onToggleReturns = vi.fn();
      v5({ onTidy, onToggleReturns, showReturns: true });
      expect(document.querySelector('.flows-canvas-zoom')?.textContent).toMatch(/^\d+%$/);
      fireEvent.click(screen.getByRole('button', { name: /^Tidy/ }));
      expect(onTidy).toHaveBeenCalledOnce();
      const toggle = screen.getByRole('button', { name: 'Return paths' });
      expect(toggle.getAttribute('aria-pressed')).toBe('true');
      fireEvent.click(toggle);
      expect(onToggleReturns).toHaveBeenCalledOnce();
    });

    it('keeps canvas shortcuts away from the tools and the step toolbar', () => {
      const actions = { onDelete: vi.fn(), onTidy: vi.fn(), onDuplicate: vi.fn() };
      v5({ selection: { kind: 'node', id: 'lost_card' }, tools: <button type="button">List</button>, ...actions });
      for (const name of ['List', 'Duplicate']) {
        const button = screen.getByRole('button', { name });
        for (const key of ['Backspace', 'Delete', 'l', '0']) fireEvent.keyDown(button, { key });
      }
      expect(actions.onDelete).not.toHaveBeenCalled();
      expect(actions.onTidy).not.toHaveBeenCalled();
      fireEvent.keyDown(screen.getByRole('button', { name: 'lost_card, AI' }), { key: 'l' });
      expect(actions.onTidy).toHaveBeenCalledOnce();
      fireEvent.keyDown(screen.getByRole('group', { name: 'Flow canvas' }), { key: 'Delete' });
      expect(actions.onDelete).toHaveBeenCalledOnce();
    });

    it('deletes a selected connection with Delete or Backspace from its focused chip or stub', async () => {
      const onDelete = vi.fn();
      v5({ selection: { kind: 'edge', id: 'lost_card:confirm_request_freeze:freeze_confirm' }, onDelete });
      const chip = screen.getByRole('button', { name: 'Connection: confirm_request_freeze' });
      await userEvent.click(chip);
      expect(document.activeElement).toBe(chip);
      await userEvent.keyboard('{Delete}');
      expect(onDelete).toHaveBeenCalledOnce();
      cleanup();
      const onStubDelete = vi.fn();
      v5({ selection: { kind: 'edge', id: 'freeze:ok:lost_card' }, onDelete: onStubDelete });
      const stub = screen.getByRole('button', { name: /^Goes back to lost_card: ok/ });
      await userEvent.click(stub);
      expect(document.activeElement).toBe(stub);
      await userEvent.keyboard('{Backspace}');
      expect(onStubDelete).toHaveBeenCalledOnce();
    });

    it('puts the step toolbar after the card in Tab order', () => {
      v5({ selection: { kind: 'node', id: 'lost_card' }, onDuplicate: vi.fn() });
      const card = screen.getByRole('button', { name: 'lost_card, AI' });
      const toolbar = screen.getByRole('toolbar', { name: 'Step tools' });
      expect(card.compareDocumentPosition(toolbar) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });

    it('says when a flow has no steps', () => {
      render(<FlowCanvas graph={{ ...lostCardV5, nodes: [], edges: [] }} layout={null} readOnly={false} selection={none} onSelect={vi.fn()} />);
      expect(screen.getByText('This flow has no steps yet')).toBeTruthy();
      expect(screen.queryByRole('button', { name: 'Add first step' })).toBeNull();
    });
  });

  describe('keyboard', () => {
    const stops = () => screen.getAllByRole('button', { name: /, (Say|Collect|AI|Confirm|Action|End|Hand to a person)$/ }).filter((n) => n.tabIndex === 0).map((n) => n.getAttribute('aria-label'));
    const node = (name: string) => screen.getByRole('button', { name });

    it('has one Tab stop, the start step by default', () => {
      show();
      expect(stops()).toEqual(['greet, Say']);
    });

    it('makes the current step the stop', () => {
      show({ current: 'block' });
      expect(stops()).toEqual(['block, Action']);
    });

    it('makes the selected step the stop, ahead of the current one', () => {
      show({ current: 'block', selection: { kind: 'node', id: 'finish' } });
      expect(stops()).toEqual(['finish, End']);
    });

    it('moves focus along edges with Right and Left', async () => {
      show();
      node('greet, Say').focus();
      await userEvent.keyboard('{ArrowRight}');
      expect(document.activeElement).toBe(node('ask_card, Collect'));
      await userEvent.keyboard('{ArrowLeft}');
      expect(document.activeElement).toBe(node('greet, Say'));
      await userEvent.keyboard('{ArrowLeft}');
      expect(document.activeElement).toBe(node('greet, Say'));
    });

    it('moves focus between steps of the same layer with Down and Up', async () => {
      show();
      node('blocked, Say').focus();
      await userEvent.keyboard('{ArrowDown}');
      expect(document.activeElement).toBe(node('handoff, Hand to a person'));
      await userEvent.keyboard('{ArrowUp}');
      expect(document.activeElement).toBe(node('blocked, Say'));
    });

    it('returns focus to the canvas group on Escape', async () => {
      show();
      node('finish, End').focus();
      await userEvent.keyboard('{Escape}');
      expect(document.activeElement).toBe(screen.getByRole('group', { name: 'Flow canvas' }));
    });
  });
});

describe('FlowCanvas diff marks', () => {
  const change = (from: typeof lostCardV4, to: typeof lostCardV5) => {
    const { marks, merged } = diffMarks(from, to);
    render(<FlowCanvas graph={merged} layout={null} catalogue={fixtureCatalogue} readOnly selection={none} onSelect={vi.fn()} diff={marks} />);
  };

  it('tags an added step and a changed step, and dims the others', () => {
    change(lostCardV4, lostCardV5);
    const added = screen.getByRole('button', { name: 'order_confirm, Confirm, added' });
    expect(added.classList.contains('is-added')).toBe(true);
    expect(within(added).getByText('Added')).toBeTruthy();
    const changed = screen.getByRole('button', { name: 'lost_card, AI, changed' });
    expect(changed.classList.contains('is-changed')).toBe(true);
    expect(within(changed).getByText('Changed')).toBeTruthy();
    const same = screen.getByRole('button', { name: 'front, AI' });
    expect(same.classList.contains('is-same')).toBe(true);
    expect(within(same).queryByText(/Added|Changed|Removed/)).toBeNull();
  });

  it('marks the new tool circle and the new connections', () => {
    change(lostCardV4, lostCardV5);
    const tool = screen.getByText('Order replacement card').closest('.flows-canvas-attach');
    expect(tool?.classList.contains('is-added')).toBe(true);
    expect(within(tool as HTMLElement).getByText('Added')).toBeTruthy();
    const stub = [...document.querySelectorAll('.flows-canvas-stub')].find((el) => el.getAttribute('aria-label')?.includes('yes'));
    expect(stub?.className).toMatch(/is-added/);
    expect(stub?.textContent).toContain('Added');
    const chips = [...document.querySelectorAll('.flows-canvas-edge-label')];
    expect(chips.find((el) => el.getAttribute('aria-label') === 'Connection: confirm_order_replacement_card')?.className).toMatch(/is-added/);
    expect(chips.find((el) => el.getAttribute('aria-label') === 'Connection: handoff_lost_card')?.className).toMatch(/is-same/);
    // a badge says its change with an icon and in its name, not by colour alone
    const badge = screen.getAllByRole('button', { name: /^Leaves to bye: / })[0];
    expect(badge?.className).toMatch(/is-same/);
  });

  it('draws a removed step as a ghost with a Removed tag', () => {
    change(lostCardV5, lostCardV4);
    const ghost = screen.getByRole('button', { name: 'order_confirm, Confirm, removed' });
    expect(ghost.classList.contains('is-removed')).toBe(true);
    expect(within(ghost).getByText('Removed')).toBeTruthy();
    expect(document.querySelector('.flows-canvas-attach.is-removed')).not.toBeNull();
  });

  it('names an added connection into a shared exit as added on its badge', () => {
    const { marks, merged } = diffMarks(lostCardV5, { ...lostCardV5, edges: [...lostCardV5.edges, { from: 'order_confirm', event: 'failed_hard', to: 'human' }] });
    render(<FlowCanvas graph={merged} layout={null} catalogue={fixtureCatalogue} readOnly selection={none} onSelect={vi.fn()} diff={marks} />);
    const badge = screen.getByRole('button', { name: 'Leaves to human: failed_hard, added' });
    expect(badge.classList.contains('is-added')).toBe(true);
    expect(badge.querySelector('.flows-canvas-exit-diff svg')).not.toBeNull();
  });

  it('shows no marks without a diff', () => {
    render(<FlowCanvas graph={lostCardV5} layout={null} catalogue={fixtureCatalogue} readOnly selection={none} onSelect={vi.fn()} />);
    expect(document.querySelector('.is-same, .is-added, .flows-canvas-diff')).toBeNull();
  });
});
