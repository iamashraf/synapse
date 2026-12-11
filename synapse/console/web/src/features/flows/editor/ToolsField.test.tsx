import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Catalogue } from '@/api';
import { ToolsField } from './ToolsField';

const tools: Catalogue['tools'] = [
  { name: 'list_cards', label: 'List cards', stateChanging: false, kind: 'lookup', sideEffect: 'read', state: 'active' },
  { name: 'check_balance', label: 'Check balance', stateChanging: false, kind: 'lookup', sideEffect: 'read', state: 'active' },
  { name: 'request_freeze', label: 'Request freeze', stateChanging: true, kind: 'bank_action', sideEffect: 'write', state: 'active' },
  { name: 'weather_now', label: 'Weather now', stateChanging: false, kind: 'connector', sideEffect: 'read', state: 'canary' },
  { name: 'tide_times', label: 'Tide times', stateChanging: false, kind: 'connector', sideEffect: 'read', state: 'active' },
];

function picker(value: readonly string[] = []) {
  render(<ToolsField value={value} agentKnown agentTools={['list_cards']} tools={tools} max={12} disabled={false} onChange={() => undefined} />);
  return screen.getAllByRole('group').map((g) => ({
    title: document.getElementById(g.getAttribute('aria-labelledby') ?? '')?.textContent,
    tools: within(g).queryAllByRole('checkbox').map((c) => c.id.split('-').pop()),
  }));
}

describe('ToolsField', () => {
  it("lists the agent's own tools first, then one group per kind", () => {
    expect(picker().map((g) => g.title)).toEqual(["This agent's tools", 'Lookups', 'Account actions', 'Connectors']);
  });

  it('puts each tool under its kind and never repeats an agent tool', () => {
    const groups = picker();
    expect(groups.find((g) => g.title === 'Lookups')?.tools).toEqual(['check_balance']);
    expect(groups.find((g) => g.title === 'Connectors')?.tools).toEqual(['weather_now', 'tide_times']);
  });

  it('marks a tool that is not active', () => {
    picker();
    const row = screen.getByLabelText('Weather now').closest('.flows-tool');
    expect(row?.textContent).toContain('not offered until active');
    expect(screen.getByLabelText('Tide times').closest('.flows-tool')?.textContent).not.toContain('not offered until active');
  });

  it('keeps a ticked tool the catalogue lacks ticked', () => {
    const groups = picker(['ghost_tool']);
    expect(groups.at(-1)?.title).toBe('Other tools');
    expect(screen.getByLabelText<HTMLInputElement>('ghost_tool (not in the catalogue)').checked).toBe(true);
  });
});
