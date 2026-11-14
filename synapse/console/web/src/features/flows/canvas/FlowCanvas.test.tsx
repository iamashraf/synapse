import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { fixtureCatalogue, fixtureFlowVersion } from '@/api/fixtures/data';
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
    expect(within(group).getAllByText('done').length).toBe(3);
    expect(within(group).getByText('yes')).toBeTruthy();
    expect(within(group).getByText('sorry-again')).toBeTruthy();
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
    expect(current[0]?.getAttribute('aria-label')).toBe('Which card did you lose?, Collect');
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

  describe('keyboard', () => {
    const stops = () => screen.getAllByRole('button', { name: /, (Say|Collect|AI|Confirm|Action|End|Hand to a person)$/ }).filter((n) => n.tabIndex === 0).map((n) => n.getAttribute('aria-label'));
    const node = (name: string) => screen.getByRole('button', { name });

    it('has one Tab stop, the start step by default', () => {
      show();
      expect(stops()).toEqual(['Hello, you have reached the…, Say']);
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
      node('Hello, you have reached the…, Say').focus();
      await userEvent.keyboard('{ArrowRight}');
      expect(document.activeElement).toBe(node('Which card did you lose?, Collect'));
      await userEvent.keyboard('{ArrowLeft}');
      expect(document.activeElement).toBe(node('Hello, you have reached the…, Say'));
      await userEvent.keyboard('{ArrowLeft}');
      expect(document.activeElement).toBe(node('Hello, you have reached the…, Say'));
    });

    it('moves focus between steps of the same layer with Down and Up', async () => {
      show();
      node('Your card is blocked., Say').focus();
      await userEvent.keyboard('{ArrowDown}');
      expect(document.activeElement).toBe(node('Caller could not be helped., Hand to a person'));
      await userEvent.keyboard('{ArrowUp}');
      expect(document.activeElement).toBe(node('Your card is blocked., Say'));
    });

    it('returns focus to the canvas group on Escape', async () => {
      show();
      node('finish, End').focus();
      await userEvent.keyboard('{Escape}');
      expect(document.activeElement).toBe(screen.getByRole('group', { name: 'Flow canvas' }));
    });
  });
});
