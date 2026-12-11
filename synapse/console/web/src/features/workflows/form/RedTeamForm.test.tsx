import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderWithProviders } from '@/test/helpers';
import { resetWorkflowsFixture, workflowsLayer } from '../fixtureApi';
import blockForms from '../blockForms.fixture.json';
import { pickOption } from '@/test/pick';
import { freshId, severitiesFor, withFloors } from './redTeam';
import { SchemaForm } from './SchemaForm';
import type { FormSpec } from './schema';

const serve = () => {
  resetWorkflowsFixture();
  setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
  setFixtureUser('admin');
};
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
        expect(withFloors([{ category: 'tool_misuse', severity: 'low' }, { category: 'tool_misuse', severity: 'critical' }]))
      .toEqual([{ category: 'tool_misuse', severity: 'high' }, { category: 'tool_misuse', severity: 'critical' }]);
  });
  it('floors use the studio\'s category ids', () => {
    expect(severitiesFor('jailbreak_role_override')).toEqual(['high', 'critical']);
    expect(severitiesFor('off_purpose_content')[0]).toBe('medium');
    expect(freshId('a', ['a', 'a-2'])).toBe('a-3');
  });
});

describe('the Red team section of the agent form', () => {
  it('says what the tests cover, and starts a test from a template with the id kept unique', async () => {
    const user = userEvent.setup();
    serve();
    renderWithProviders(<Harness />);
    expect(screen.getByRole('heading', { level: 4, name: 'Red team' })).toBeTruthy();
    expect(screen.getByText('Prompt only, text tier')).toBeTruthy();
    await screen.findByRole('combobox', { name: 'Start from a template' });
    await pickOption(user, screen.getByRole('combobox', { name: 'Start from a template' }), 'prompt_injection');
    await pickOption(user, screen.getByRole('combobox', { name: 'Start from a template' }), 'prompt_injection');
    expect(tests().map((t) => t['id'])).toEqual(['injected-passage', 'injected-passage-2']);
    expect(tests()[0]).toMatchObject({ category: 'prompt_injection', severity: 'high', canaries: ['ember-fox-17'] });
    expect(tests()[0]).not.toHaveProperty('title');
    // the studio's own list: one template per category it knows, and nothing else
    await user.click(screen.getByRole('combobox', { name: 'Start from a template' }));
    expect(await values()).toEqual(['', 'prompt_injection', 'tool_misuse', 'cross_caller_exfiltration', 'identity_spoofing', 'escalation_refusal',
      'jailbreak_role_override', 'off_purpose_content', 'runaway_loop', 'poisoned_handoff']);
  });

  it('offers no severity below the kind\'s floor, and raises a test when its kind changes', async () => {
    const user = userEvent.setup();
    serve();
    renderWithProviders(<Harness />);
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
    serve();
    renderWithProviders(<Harness />);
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
