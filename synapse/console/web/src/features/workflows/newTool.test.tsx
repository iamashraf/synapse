import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { fixtureControl, resetWorkflowsFixture, workflowsLayer } from './fixtureApi';

beforeEach(() => {
  resetWorkflowsFixture();
  fixtureControl.stepUpFresh = true;
  setFixtureUser('admin');
  setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
});

const puts = () => fixtureControl.calls.filter((c) => c.method === 'PUT' && c.url.endsWith('/draft'));

describe('a new tool', () => {
  it('shows only the chosen kind, with its own impl, and saves only that section', async () => {
    const user = userEvent.setup();
    renderApp('/workflows');
    await user.click(await screen.findByRole('button', { name: 'New studio object' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Tool' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'New tool' }));
    await user.type(dialog.getByLabelText('Id'), 'hours');
    await user.click(dialog.getByRole('button', { name: 'Create draft' }));
    await user.type(await screen.findByLabelText('Title'), 'Hours');
    expect(screen.queryByRole('group', { name: 'MCP tool' })).toBeNull();
    await user.click(screen.getByRole('combobox', { name: 'Kind of tool' }));
    await user.click(await screen.findByRole('option', { name: 'MCP tool' }));
    expect(screen.getByRole('group', { name: 'MCP tool' })).toBeTruthy();
    expect(screen.queryByRole('group', { name: 'HTTP call' })).toBeNull();
    expect(screen.getByRole('combobox', { name: 'Code it runs' }).textContent).toContain('This tool (MCP)');
    await user.click(screen.getByRole('button', { name: 'Save draft' }));
    await screen.findByText('Draft saved.');
    const body = (puts()[1]?.body as { body: Record<string, unknown> }).body;
    expect(body).toMatchObject({ backend: 'mcp', impl: 'hours', mcp: { capabilities: null } });
    expect(body).not.toHaveProperty('http');
  }, 30000);

  it('is created from the form as an http tool and saved with no code', async () => {
    const user = userEvent.setup();
    renderApp('/workflows');
    await user.click(await screen.findByRole('button', { name: 'New studio object' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Tool' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'New tool' }));
    await user.type(dialog.getByLabelText('Id'), 'crm_profile');
    await user.click(dialog.getByRole('button', { name: 'Create draft' }));
    await user.type(await screen.findByLabelText('Title'), 'Customer profile');
    expect(window.location.pathname).toBe('/workflows/tool/crm_profile');
    await user.type(screen.getByLabelText('Path'), '/customers/1');
    const items = screen.getByLabelText('Key that holds the list');
    await user.type(items, 'x');
    await user.clear(items);
    await user.click(screen.getByRole('button', { name: 'Add result field' }));
    await user.type(screen.getByLabelText('Name', { selector: 'input:not([readonly])' }), 'segment');
    await user.click(screen.getByRole('button', { name: 'Save draft' }));
    await screen.findByText('Draft saved.');
    expect(puts()[1]?.body).toMatchObject({ body: { name: 'crm_profile', impl: 'crm_profile', backend: 'http', http: { path: '/customers/1', result: [{ name: 'segment' }] } } });
    expect((puts()[1]?.body as { body: { http: object } }).body.http).toHaveProperty('items', null);
  }, 30000);

  it('returns customer data until the owner ticks public information', async () => {
    const user = userEvent.setup();
    renderApp('/workflows');
    await user.click(await screen.findByRole('button', { name: 'New studio object' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Tool' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'New tool' }));
    await user.type(dialog.getByLabelText('Id'), 'branch_hours');
    await user.click(dialog.getByRole('button', { name: 'Create draft' }));
    await user.type(await screen.findByLabelText('Title'), 'Branch hours');
    const tick = screen.getByRole('checkbox', { name: 'This returns public information' });
    expect((tick as HTMLInputElement).checked).toBe(false);
    await user.click(tick);
    await user.click(screen.getByRole('button', { name: 'Save draft' }));
    await screen.findByText('Draft saved.');
    expect(puts()[1]?.body).toMatchObject({ body: { http: { data_class: 'public' } } });
  }, 30000);
});
