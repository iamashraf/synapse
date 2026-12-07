import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import agentForm from '../agentForm.fixture.json';
import { SchemaForm } from './SchemaForm';
import { prune, type FormSpec } from './schema';

const spec = agentForm as unknown as FormSpec;
let latest: Record<string, unknown> = {};
function Harness({ form = spec, issues = [] }: { readonly form?: FormSpec; readonly issues?: readonly { code: string; path: string; message: string }[] }) {
  const [value, setValue] = useState<Record<string, unknown>>(form.template);
  return <SchemaForm spec={form} value={value} issues={issues} onChange={(v) => { latest = v; setValue(v); }} />;
}

describe('the schema form on the real agent schema', () => {
  it('labels every field, locks the name and shows tools with their identity level and state change', () => {
    render(<Harness />);
    expect(screen.getByLabelText('Name').hasAttribute('readonly')).toBe(true);
    for (const label of ['Title', 'Responsibility', 'What it does', 'How it speaks', 'Menu phrase', 'Handoff queue']) expect(screen.getByLabelText(label)).toBeTruthy();
    const tools = within(screen.getByRole('group', { name: 'Tools' }));
    expect(tools.getByRole('checkbox', { name: /Freeze a lost card/ })).toBeTruthy();
    expect(tools.getAllByText('Changes data').length).toBeGreaterThan(0);
    expect(screen.getByRole('group', { name: 'Knowledge tags' })).toBeTruthy();
    expect(screen.getByRole('combobox', { name: 'Identity level required' })).toBeTruthy();
  });

  it('builds the body: text, tools, a note per granted tool, phrases one per line, numbers and scenarios', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.type(screen.getByLabelText('Title'), 'Card coach');
    await user.click(screen.getByRole('checkbox', { name: /List the caller's cards/ }));
    await user.type(screen.getByLabelText("Note for list_cards"), 'Use it first.');
    await user.type(screen.getByLabelText('Phrases that belong here'), 'one{Enter}{Enter}two');
    await user.clear(screen.getByLabelText('Longest conversation, in turns'));
    await user.type(screen.getByLabelText('Longest conversation, in turns'), '12');
    await user.click(screen.getByRole('button', { name: 'Add test scenario' }));
    await user.type(screen.getByLabelText('What should happen'), 'It lists the cards.');
    const body = prune(latest);
    expect(body).toMatchObject({
      title: 'Card coach', grants: ['list_cards'], prompt: { tool_notes: { list_cards: 'Use it first.' } },
      routing: { intents_yes: ['one', 'two'] }, limits: { max_turns: 12 }, scenarios: [{ expect: 'It lists the cards.' }],
    });
  });

  it('ties a server problem and a limit to its field', async () => {
    const user = userEvent.setup();
    render(<Harness issues={[{ code: 'tag_unknown', path: 'knowledge_tags[0]', message: 'knowledge tag is not defined' },
      { code: 'schema', path: 'prompt.role', message: 'text is too long' }]} />);
    const role = screen.getByLabelText('What it does');
    expect(role.getAttribute('aria-invalid')).toBe('true');
    expect(document.getElementById(role.getAttribute('aria-describedby') ?? '')?.textContent).toContain('text is too long');
    expect(within(screen.getByRole('group', { name: 'Knowledge tags' })).getByText('knowledge tag is not defined')).toBeTruthy();
    await user.click(screen.getByLabelText('Title'));
    await user.tab();
    expect(screen.getByLabelText('Title').getAttribute('aria-invalid')).toBe('true');
    expect(screen.getByText('Required.')).toBeTruthy();
  });

  it('falls back to JSON for a free-form object, so any kind can be edited', async () => {
    const user = userEvent.setup();
    const any: FormSpec = { schema: { type: 'object', properties: { params: { type: 'object', additionalProperties: true } }, required: ['params'] }, choices: {}, template: { params: {} } };
    render(<Harness form={any} />);
    const box = screen.getByLabelText('Params');
    await user.clear(box);
    await user.type(box, '{{"line":"BYE"}');
    expect(latest).toEqual({ params: { line: 'BYE' } });
    await user.type(box, 'x');
    expect(screen.getByText('This is not valid JSON. The last valid value is kept.')).toBeTruthy();
  });
});
