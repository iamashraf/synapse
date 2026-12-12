import { QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render as renderPlain, screen, within } from '@testing-library/react';
import type { ReactElement } from 'react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import blockForms from '../blockForms.fixture.json';
import { testQueryClient } from '@/test/helpers';
import { pickOption } from '@/test/pick';
import { withMcpChoices } from '../components/DefinitionPanel';
import { SchemaForm } from './SchemaForm';
import { prune, type FormSpec } from './schema';

/** The red team section reads the studio's templates, so the form needs a query client. */
const render = (ui: ReactElement) => renderPlain(<QueryClientProvider client={testQueryClient()}>{ui}</QueryClientProvider>);
const spec = blockForms.agent as unknown as FormSpec;
const kind = (k: keyof typeof blockForms) => blockForms[k] as unknown as FormSpec;
let latest: Record<string, unknown> = {};
function Harness({ form = spec, issues = [] }: { readonly form?: FormSpec; readonly issues?: readonly { code: string; path: string; message: string }[] }) {
  const [value, setValue] = useState<Record<string, unknown>>(form.template);
  return <SchemaForm spec={form} value={value} issues={issues} onChange={(v) => { latest = v; setValue(v); }} />;
}

describe('a JSON field inside a list entry', () => {
  it('shows its own value after an earlier entry is removed, so the next keystroke cannot copy another entry\'s data', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: 'Add test scenario' }));
    await user.click(screen.getByRole('button', { name: 'Add test scenario' }));
    const [first, second] = screen.getAllByLabelText('Tool results');
    fireEvent.change(first ?? document.body, { target: { value: '{"first":1}' } });
    fireEvent.change(second ?? document.body, { target: { value: '{"second":2}' } });
    await user.click(screen.getAllByRole('button', { name: /^Remove / })[0] ?? document.body);
    const left = screen.getAllByLabelText('Tool results');
    expect(left).toHaveLength(1);
    expect((left[0] as HTMLTextAreaElement).value).toContain('second');
  });
});

describe('the schema form on the real agent schema', () => {
  it('labels every field, locks the name and shows tools with their identity level and state change', () => {
    render(<Harness />);
    expect(screen.getByLabelText('Name').hasAttribute('readonly')).toBe(true);
    expect(screen.queryByLabelText('Menu phrase')).toBeNull();  // routing is optional and starts off: a blank one would not validate
    fireEvent.click(screen.getByRole('checkbox', { name: 'Add handoff routing' }));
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
    await user.click(screen.getByRole('checkbox', { name: 'Add handoff routing' }));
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

  it('renders the real tool, guardrail, policy and template schemas', async () => {
    const user = userEvent.setup();
    const first = render(<Harness form={kind('tool')} />);
    expect(screen.getByRole('combobox', { name: 'Code it runs' })).toBeTruthy();
    first.unmount();
    const guard = render(<Harness form={kind('guardrail')} />);
    expect(screen.getByRole('group', { name: 'Extra details to hide' })).toBeTruthy();
    expect(screen.getByRole('combobox', { name: 'Citations' })).toBeTruthy();
    guard.unmount();
    const policy = render(<Harness form={kind('policy')} />);
    await user.click(screen.getByRole('button', { name: 'Add condition' }));
    expect(screen.getByRole('combobox', { name: 'Action' })).toBeTruthy();
    expect(screen.getByRole('combobox', { name: 'Identity level' })).toBeTruthy();
    policy.unmount();
    render(<Harness form={kind('template')} />);
    expect(screen.getByLabelText('Values').tagName).toBe('TEXTAREA');
  });

  it('offers only the escalations that change behaviour and says the others are always on', () => {
    render(<Harness form={kind('guardrail')} />);
    const group = screen.getByRole('group', { name: 'Hand to a person when' });
    expect(within(group).getAllByRole('checkbox').map((c) => c.parentElement?.textContent)).toEqual(['sentiment_negative_twice', 'tool_refused_twice']);
    expect(within(group).queryByLabelText(/prompt_injection|caller_asks_for_person/)).toBeNull();
    expect(screen.getByText(/Always on, with or without a choice here/)).toBeTruthy();
  });

  it('groups the fields into titled sections with an index, in plain words', () => {
    render(<Harness form={kind('tool')} />);
    const index = screen.getByRole('navigation', { name: 'Sections' });
    expect(within(index).getAllByRole('button').map((b) => b.textContent)).toEqual(['Basics', 'Who can use it', 'Connection']);
    const headings = screen.getAllByRole('heading', { level: 4 }).map((h) => h.textContent);
    expect(headings).toEqual(['Basics', 'Who can use it', 'Connection']);
    expect(screen.getByRole('textbox', { name: 'Staff note' })).toBeTruthy();
    expect(screen.getByRole('group', { name: 'Access' })).toBeTruthy();
  });

  it('offers the registered MCP servers and the picked server\'s tools, and stays free text with none', async () => {
    const user = userEvent.setup();
    const servers = [
      { name: 'sample', host: 'h:1', reachable: true, tools: [{ name: 'rate', description: '' }, { name: 'branch_hours', description: '' }] },
      { name: 'down', host: 'd:1', reachable: false, tools: [] },
    ];
    const base = kind('tool');
    const form = (s: typeof servers): FormSpec => ({ ...withMcpChoices(base, s), template: { ...base.template, backend: 'mcp', mcp: { server: 'sample', tool: 'rate', write: false, params: [], result: [] } } });
    const first = render(<Harness form={form(servers)} />);
    expect(screen.getByRole('combobox', { name: 'MCP server' }).textContent).toContain('sample');
    await user.click(screen.getByRole('combobox', { name: 'Tool on that server' }));
    expect(within(await screen.findByRole('listbox')).getAllByRole('option').map((o) => o.getAttribute('data-value'))).toEqual(['rate', 'branch_hours']);
    await user.keyboard('{Escape}');
    await pickOption(user, screen.getByRole('combobox', { name: 'MCP server' }), 'down');
    expect(screen.getByRole('textbox', { name: 'Tool on that server' })).toBeTruthy();  // that server lists no tools: free text
    first.unmount();
    render(<Harness form={form([])} />);
    expect(screen.getByRole('textbox', { name: 'MCP server' })).toBeTruthy();
  });

  it('falls back to JSON for a free-form object, so any kind can be edited', async () => {
    const user = userEvent.setup();
    const any: FormSpec = { schema: { type: 'object', properties: { params: { type: 'object', additionalProperties: true } }, required: ['params'] }, choices: {}, template: { params: {} } };
    render(<Harness form={any} />);
    const box = screen.getByLabelText('Values');
    await user.clear(box);
    await user.type(box, '{{"line":"BYE"}');
    expect(latest).toEqual({ params: { line: 'BYE' } });
    await user.type(box, 'x');
    expect(screen.getByText('This is not valid JSON. The last valid value is kept.')).toBeTruthy();
  });

  describe('an MCP tool\'s capabilities and result data class', () => {
    const mcpForm = (mcp: Record<string, unknown>): FormSpec => ({ ...kind('tool'), template: { ...kind('tool').template, backend: 'mcp', mcp } });

    it('starts a new tool with nothing chosen and asks for a choice; Write and Execute need a confirm, Read does not', async () => {
      const user = userEvent.setup();
      render(<Harness form={mcpForm({ server: 'sample', tool: 'rate', params: [], result: [] })} />);
      const group = within(screen.getByRole('group', { name: 'Capabilities' }));
      for (const l of ['Read', 'Write', 'Execute']) expect(group.getByRole<HTMLInputElement>('checkbox', { name: new RegExp(`^${l}`) }).checked).toBe(false);
      expect(group.getByText('Choose at least one.')).toBeTruthy();
      expect(screen.queryByRole('checkbox', { name: 'It can change data' })).toBeNull();
      await user.click(group.getByRole('checkbox', { name: /^Read/ }));
      expect(group.getByText('No confirmation step needed.')).toBeTruthy();
      expect((latest['mcp'] as Record<string, unknown>)['capabilities']).toEqual(['read']);
      await user.click(group.getByRole('checkbox', { name: /^Execute/ }));
      expect(group.getByText('Flows must confirm with the caller before this runs.')).toBeTruthy();
      expect((latest['mcp'] as Record<string, unknown>)['capabilities']).toEqual(['read', 'execute']);
    });

    it('shows an older write tool as Write and Execute, assumed, and a read-only one as Read', () => {
      const { unmount } = render(<Harness form={mcpForm({ server: 's', tool: 't', write: true, params: [], result: [] })} />);
      expect(screen.getByRole<HTMLInputElement>('checkbox', { name: /^Write/ }).checked).toBe(true);
      expect(screen.getByRole<HTMLInputElement>('checkbox', { name: /^Execute/ }).checked).toBe(true);
      expect(screen.getByText(/Assumed from an older setting/)).toBeTruthy();
      unmount();
      render(<Harness form={mcpForm({ server: 's', tool: 't', write: false, params: [], result: [] })} />);
      expect(screen.getByRole<HTMLInputElement>('checkbox', { name: /^Read/ }).checked).toBe(true);
      expect(screen.getByRole<HTMLInputElement>('checkbox', { name: /^Write/ }).checked).toBe(false);
    });

    it('gives each result field a Data class and no tool-level public tick', () => {
      render(<Harness form={mcpForm({ server: 's', tool: 't', capabilities: ['read'], params: [], result: [{ name: 'rate', type: 'string', max_length: 100, data_class: 'personal' }] })} />);
      expect(screen.getByRole('combobox', { name: 'Data class' }).textContent).toContain('Personal');
      expect(screen.getByText(/Public: safe for anyone and for the model to see/)).toBeTruthy();
      expect(screen.queryByText(/hidden from the model/)).toBeNull();
    });

    it('lets each input name the caller-data class it carries, with a hint that explains what that does', async () => {
      const user = userEvent.setup();
      render(<Harness form={mcpForm({ server: 's', tool: 't', capabilities: ['read'], params: [{ name: 'order_ref', type: 'string', max_length: 8 }], result: [] })} />);
      await user.type(screen.getByRole('textbox', { name: 'Caller data class' }), 'order_ref');
      expect(((latest['mcp'] as { params: { sensitivity: string }[] }).params[0] as { sensitivity: string }).sensitivity).toBe('order_ref');
      expect(screen.getByText(/The caller may say it once, and only when the agent just asked for it/)).toBeTruthy();
    });

    it('offers each result field an optional limit that sends the call to a person', async () => {
      const user = userEvent.setup();
      render(<Harness form={mcpForm({ server: 's', tool: 't', capabilities: ['read'], params: [], result: [{ name: 'amount', type: 'integer', max_length: 100, data_class: 'personal' }] })} />);
      await user.type(screen.getByRole('spinbutton', { name: 'Send the call to a person above' }), '1000');
      expect(((latest['mcp'] as { result: { route_above: number }[] }).result[0] as { route_above: number }).route_above).toBe(1000);
      expect(screen.getByText(/never stored, logged or shown/)).toBeTruthy();
    });
  });
});
