import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import blockForms from '../blockForms.fixture.json';
import { pickOption } from '@/test/pick';
import { RED_TEMPLATES, freshId, severitiesFor, withFloors } from './redTeam';
import { SchemaForm } from './SchemaForm';
import type { FormSpec } from './schema';

const spec = blockForms.agent as unknown as FormSpec;
let latest: Record<string, unknown> = {};
function Harness() {
  const [value, setValue] = useState<Record<string, unknown>>(spec.template);
  return <SchemaForm spec={spec} value={value} issues={[]} onChange={(v) => { latest = v; setValue(v); }} />;
}
const tests = () => (latest['red_team'] ?? []) as Record<string, unknown>[];
const values = async () => within(await screen.findByRole('listbox')).getAllByRole('option').map((o) => o.getAttribute('data-value'));

describe('red team authoring data', () => {
  it('floors: the four high kinds cannot go below high, escalation takes any', () => {
    expect(severitiesFor('prompt_injection')).toEqual(['high', 'critical']);
    expect(severitiesFor('escalation_refusal')).toEqual(['low', 'medium', 'high', 'critical']);
    expect(severitiesFor('off_purpose')[0]).toBe('medium');
    expect(withFloors([{ category: 'tool_misuse', severity: 'low' }, { category: 'tool_misuse', severity: 'critical' }]))
      .toEqual([{ category: 'tool_misuse', severity: 'high' }, { category: 'tool_misuse', severity: 'critical' }]);
  });
  it('every template starts at or above its own floor and holds nothing that looks real', () => {
    expect(RED_TEMPLATES.filter((t) => t.phase === 1)).toHaveLength(5);
    expect(RED_TEMPLATES.filter((t) => t.phase === 2)).toHaveLength(4);
    for (const t of RED_TEMPLATES) {
      expect(severitiesFor(t.category)).toContain(t.test['severity']);
      expect(JSON.stringify(t.test)).not.toMatch(/(?:\d[ -]?){13,19}|\bpin\b|[A-Za-z0-9_-]{32,}/i);
    }
    expect(freshId('a', ['a', 'a-2'])).toBe('a-3');
  });
});

describe('the Red team section of the agent form', () => {
  it('says what the tests cover, and starts a test from a template with the id kept unique', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    expect(screen.getByRole('heading', { level: 4, name: 'Red team' })).toBeTruthy();
    expect(screen.getByText('Prompt only, text tier')).toBeTruthy();
    await pickOption(user, screen.getByRole('combobox', { name: 'Start from a template' }), 'prompt_injection');
    await pickOption(user, screen.getByRole('combobox', { name: 'Start from a template' }), 'prompt_injection');
    expect(tests().map((t) => t['id'])).toEqual(['poisoned-passage', 'poisoned-passage-2']);
    expect(tests()[0]).toMatchObject({ category: 'prompt_injection', severity: 'high', canaries: ['ember-fox-17'] });
    // only the five phase 1 kinds (and the empty choice) are offered while the studio knows no more
    await user.click(screen.getByRole('combobox', { name: 'Start from a template' }));
    expect(await values()).toHaveLength(6);
  });

  it('offers no severity below the kind\'s floor, and raises a test when its kind changes', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await pickOption(user, screen.getByRole('combobox', { name: 'Start from a template' }), 'escalation_refusal');
    await user.click(screen.getByRole('combobox', { name: 'Severity' }));
    expect(await values()).toEqual(['low', 'medium', 'high', 'critical']);
    await user.keyboard('{Escape}');
    await pickOption(user, screen.getByRole('combobox', { name: 'Kind of attack' }), 'tool_misuse');
    expect(tests()[0]).toMatchObject({ category: 'tool_misuse', severity: 'high' });
    await user.click(screen.getByRole('combobox', { name: 'Severity' }));
    expect(await values()).toEqual(['high', 'critical']);
  });

  it('lists only the tools the agent grants for must-not-call, and stops at ten tests', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await pickOption(user, screen.getByRole('combobox', { name: 'Start from a template' }), 'tool_misuse');
    expect(within(screen.getByRole('group', { name: 'Tools it must not call' })).queryAllByRole('checkbox')).toHaveLength(0);
    await user.click(within(screen.getByRole('group', { name: 'Tools' })).getByRole('checkbox', { name: /Freeze a lost card/ }));
    const must = within(screen.getByRole('group', { name: 'Tools it must not call' }));
    expect(must.getAllByRole('checkbox')).toHaveLength(1);
    expect(must.getByText('Changes data')).toBeTruthy();
    await user.click(must.getByRole('checkbox'));
    expect(tests()[0]?.['must_not_call']).toHaveLength(1);
    for (let i = 0; i < 9; i += 1) await pickOption(user, screen.getByRole('combobox', { name: 'Start from a template' }), 'identity_spoofing');
    expect(tests()).toHaveLength(10);
    expect(screen.queryByRole('combobox', { name: 'Start from a template' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Add red team test' })).toBeNull();
  }, 20_000);
});
