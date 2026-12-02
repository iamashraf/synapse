import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

const fail = (message: string): never => { throw new Error(message); };
import { setTransport } from '@/api';
import { resetAssistantFixture, seedFixtureFlowDraft } from '@/api/fixtures/assistant';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureGraph } from '@/api/fixtures/data';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';

const NAME = 'card-lost';
const wide = window.innerWidth;
beforeEach(() => {
  resetAssistantFixture();
  setTransport(fixtureTransport);
  setFixtureUser('admin');
  seedFixtureFlowDraft(NAME, fixtureGraph(NAME), 3);
});
afterEach(() => { window.innerWidth = wide; });

const open = async (width: number) => {
  window.innerWidth = width;
  renderApp(`/builder/flows/${NAME}`);
  await screen.findByRole('group', { name: 'Flow canvas' });
  return document.querySelector<HTMLElement>('.builder-ws') ?? fail('no workspace');
};
const tabs = () => screen.queryByRole('tablist', { name: 'Workspace' });
const tabBar = () => within(tabs() ?? fail('no tabs'));
const select = (name: RegExp) => { const node = within(screen.getByRole('group', { name: 'Flow canvas' })).getAllByRole('button', { name: /, (Say|Collect|AI|Confirm|Action|End|Hand to a person)$/ }).find((n) => name.test(n.getAttribute('aria-label') ?? '')); if (node === undefined) throw new Error('no node'); fireEvent.click(node); };

describe('workspace layouts', () => {
  it('at 1440 the canvas, the step panel and the chat sit side by side, with no tabs', async () => {
    const root = await open(1440);
    expect(root.dataset['layout']).toBe('wide');
    expect(tabs()).toBeNull();
    select(/./);
    const dock = (await screen.findByRole('tablist', { name: 'Step panel' })).closest('.flows-dock');
    expect(root.querySelector('.builder-ws-main')?.contains(dock)).toBe(true);
    expect(screen.getByRole('region', { name: 'Builder chat' }).hidden).toBe(false);
  });

  it('at 1280 the chat and the step settings share one slot behind two tabs, and a selected step opens Step settings', async () => {
    const root = await open(1280);
    expect(root.dataset['layout']).toBe('mid');
    const bar = tabBar();
    expect(bar.getByRole('tab', { name: 'Chat' }).getAttribute('aria-selected')).toBe('true');
    select(/./);
    await waitFor(() => { expect(bar.getByRole('tab', { name: 'Step settings' }).getAttribute('aria-selected')).toBe('true'); });
    const dock = (await screen.findByRole('tablist', { name: 'Step panel' })).closest('.flows-dock');
    expect(root.querySelector('.builder-ws-side')?.contains(dock)).toBe(true);
    await userEvent.click(bar.getByRole('tab', { name: 'Chat' }));
    expect(root.querySelector('.builder-ws-chat')?.hasAttribute('hidden')).toBe(false);
  });

  it('at 900 Canvas and Chat are tabs, the chat stays mounted behind the canvas, and the step panel sits under the canvas', async () => {
    const root = await open(900);
    expect(root.dataset['layout']).toBe('narrow');
    const bar = tabBar();
    expect(bar.getByRole('tab', { name: 'Canvas' }).getAttribute('aria-selected')).toBe('true');
    expect(root.querySelector('.builder-ws-side')?.hasAttribute('hidden')).toBe(true);
    expect(root.querySelector('.builder-ws-side')?.querySelector('button')).not.toBeNull(); // mounted, so voice would keep running
    select(/./);
    const dock = (await screen.findByRole('tablist', { name: 'Step panel' })).closest('.flows-dock');
    expect(root.querySelector('.builder-ws-inspector')?.contains(dock)).toBe(true);
    await userEvent.click(bar.getByRole('tab', { name: 'Chat' }));
    expect(root.dataset['tab']).toBe('chat');
    expect(root.querySelector('.builder-ws-side')?.hasAttribute('hidden')).toBe(false);
  });

  it('follows a resize', async () => {
    const root = await open(1440);
    act(() => { window.innerWidth = 900; window.dispatchEvent(new Event('resize')); });
    await waitFor(() => { expect(root.dataset['layout']).toBe('narrow'); });
  });
});
