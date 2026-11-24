import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { setTransport, type FlowSummary } from '@/api';
import { fixtureFlowList } from '@/api/fixtures/data';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { lostCardV4 } from '@/api/fixtures/lostCardLine';
import { AuthProvider } from '@/auth';
import { ToastProvider } from '@/ui';
import { testQueryClient } from '@/test/helpers';
import { VersionsView } from './VersionsView';

// The server adds `can` to each flow; the fixture list leaves it out.
const lost = { ...fixtureFlowList.items.find((f) => f.name === 'lost_card_line'), can: ['flows.read', 'flows.draft', 'flows.publish'] } as FlowSummary;

function show(over: { flow?: FlowSummary; dirty?: boolean; user?: 'admin' | 'supervisor' } = {}) {
  setFixtureUser(over.user ?? 'admin');
  const onOpen = vi.fn();
  const onReview = vi.fn();
  const client = testQueryClient();
  render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <ToastProvider>
          <VersionsView flow={over.flow ?? lost} version="v005" dirty={over.dirty ?? false} onOpen={onOpen} onReview={onReview} />
        </ToastProvider>
      </AuthProvider>
    </QueryClientProvider>,
  );
  return { onOpen, onReview };
}
const ready = () => screen.findByText('Lost card line, test only');
const rowOf = (version: string) => {
  const found = screen.getAllByRole('row').find((r) => within(r).queryByText(version) !== null);
  if (!found) throw new Error(`no row for ${version}`);
  return found;
};

describe('VersionsView', () => {
  it('lists the newest version first with its state, author and phone numbers', async () => {
    show();
    expect(await screen.findByText('Lost card line, test only')).toBeTruthy();
    const rows = screen.getAllByRole('row').slice(1);
    expect(rows.map((r) => within(r).getAllByRole('cell')[0]?.textContent)).toEqual(['v5', 'v4']);
    expect(within(rowOf('v5')).getByText('Draft')).toBeTruthy();
    expect(within(rowOf('v5')).getByText('None')).toBeTruthy();
    expect(within(rowOf('v4')).getByText('Published')).toBeTruthy();
    expect(within(rowOf('v4')).getByText('Lost card line, test only')).toBeTruthy();
  });

  it('opens a version, and reviews a draft', async () => {
    const { onOpen, onReview } = show();
    await userEvent.click(within(rowOf('v4')).getByRole('button', { name: 'Open' }));
    expect(onOpen).toHaveBeenCalledWith('v004');
    await userEvent.click(within(rowOf('v5')).getByRole('button', { name: 'Review' }));
    expect(onReview).toHaveBeenCalledWith('v005');
    expect(within(rowOf('v4')).queryByRole('button', { name: 'Review' })).toBeNull();
  });

  it('says the server does not list phone numbers when bindings are absent', () => {
    const { bindings: _drop, ...bare } = lost;
    show({ flow: bare });
    expect(screen.getAllByText('Not listed by this server')).toHaveLength(2);
  });

  it('rolls back after a confirmation: a new draft with the old steps, built on the latest version', async () => {
    let sent: { graph: unknown; base: { version: string; sha256: string } } | undefined;
    setTransport(async (req) => {
      if (req.method === 'POST' && req.url.endsWith('/drafts')) sent = JSON.parse(req.body ?? '{}') as typeof sent;
      return fixtureTransport(req);
    });
    const { onOpen } = show();
    await ready();
    await userEvent.click(await within(rowOf('v4')).findByRole('button', { name: 'Roll back' }));
    const dialog = await screen.findByRole('dialog', { name: 'Roll back to v4?' });
    expect(within(dialog).getByText('This makes a new draft with the steps of v4. Nothing changes for callers until you publish it.')).toBeTruthy();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Roll back to v4' }));
    await waitFor(() => { expect(onOpen).toHaveBeenCalledWith('v006'); });
    expect(sent?.graph).toEqual(JSON.parse(JSON.stringify(lostCardV4)));
    expect(sent?.base).toEqual({ version: 'v005', sha256: lost.versions.find((v) => v.version === 'v005')?.sha256 });
  });

  it('shows why a roll back was refused, in the dialog', async () => {
    setTransport(async (req) => (req.method === 'POST' && req.url.endsWith('/drafts')
      ? new Response(JSON.stringify({ error: { code: 'flows_busy', message: 'm', ref: 'e-9' } }), { status: 409, headers: { 'content-type': 'application/json' } })
      : fixtureTransport(req)));
    const { onOpen } = show();
    await ready();
    await userEvent.click(await within(rowOf('v4')).findByRole('button', { name: 'Roll back' }));
    const dialog = await screen.findByRole('dialog', { name: 'Roll back to v4?' });
    await userEvent.click(within(dialog).getByRole('button', { name: 'Roll back to v4' }));
    expect(await within(dialog).findByText('Not saved. Someone else is changing the flows.')).toBeTruthy();
    expect(onOpen).not.toHaveBeenCalled();
  });

  it('has no Roll back without permission to save drafts', async () => {
    show({ user: 'supervisor', flow: { ...lost, can: ['flows.read'] } });
    await screen.findByText('Lost card line, test only');
    expect(screen.queryByRole('button', { name: 'Roll back' })).toBeNull();
  });

  it('waits for unsaved edits before rolling back', async () => {
    show({ dirty: true });
    await ready();
    const button = await within(rowOf('v4')).findByRole('button', { name: 'Roll back' });
    expect(button.getAttribute('aria-disabled')).toBe('true');
    await userEvent.click(button);
    expect(screen.queryByRole('dialog')).toBeNull();
    await userEvent.hover(button);
    expect(await screen.findByText('Save or discard your edits first.')).toBeTruthy();
  });
});
