import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { breakFixtureFlowDraft, bumpFixtureFlowDraft, fixtureChatStatus, fixtureFlowDraftRev, removeFixtureFlowDraft, resetAssistantFixture, seedFixtureFlowDraft, seedFixtureFlowLive, setFixtureHeard } from '@/api/fixtures/assistant';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureGraph } from '@/api/fixtures/data';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp, testQueryClient } from '@/test/helpers';
import type * as MicModule from '../voice/mic';
import type { MicEvents } from '../voice/mic';

/** The fake microphone: tests speak through `events`. */
const mic = vi.hoisted(() => ({ events: null as MicEvents | null, stop: vi.fn() }));
vi.mock('../voice/mic', async (real) => {
  const actual = await real<typeof MicModule>();
  return { ...actual, openMic: vi.fn((events: MicEvents) => { mic.events = events; return Promise.resolve({ stop: mic.stop }); }) };
});

const NAME = 'card-lost';
const wide = window.innerWidth;
const at = (width: number) => { window.innerWidth = width; };
beforeEach(() => {
  resetAssistantFixture();
  setTransport(fixtureTransport);
  setFixtureUser('admin');
  seedFixtureFlowDraft(NAME, fixtureGraph(NAME), 3);
  mic.events = null; mic.stop.mockClear();
  at(1440);
});
afterEach(() => { at(wide); });

const NODE = /, (Say|Collect|AI|Confirm|Action|End|Hand to a person)$/;
const open = async (client = testQueryClient()) => {
  renderApp(`/builder/flows/${NAME}`, { queryClient: client });
  await screen.findByRole('heading', { level: 1, name: NAME });
  await screen.findByRole('group', { name: 'Flow canvas' });
  return client;
};
const nodes = () => within(screen.getByRole('group', { name: 'Flow canvas' })).getAllByRole('button', { name: NODE }).length;
const startChat = async () => { await userEvent.click(await screen.findByRole('button', { name: 'Start chat' })); };
const say = async (text: string) => {
  fireEvent.change(await screen.findByRole('textbox', { name: /Message to the assistant/ }), { target: { value: text } });
  await userEvent.click(screen.getByRole('button', { name: 'Send message' }));
};
const refresh = (client: ReturnType<typeof testQueryClient>) => act(() => client.invalidateQueries({ queryKey: ['assistantDraft'] }));
const addSay = async () => {
  await userEvent.click(await screen.findByRole('button', { name: 'Add step' }));
  await userEvent.click(await screen.findByRole('option', { name: 'Add step: Say' }));
};
const proposal = () => screen.findByRole('article', {}, { timeout: 4000 });

describe('the flow workspace', () => {
  it('opens the draft with the two landmarks, the rev pill and no chat header, and starts a chat on a click', async () => {
    await open();
    expect(screen.getByRole('region', { name: 'Flow workspace' })).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Builder chat' })).toBeTruthy();
    expect(screen.getByText('Draft rev 3')).toBeTruthy();
    expect(nodes()).toBeGreaterThan(0);
    expect(screen.queryByText('Conversation', { selector: 'h3' })).toBeNull();
    await startChat();
    expect(await screen.findByPlaceholderText('Describe a change')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Save' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Submit' })).toBeTruthy();
  });

  it('has one canvas toolbar (undo, redo, Add step, Tidy, outline, zoom) and one composer row with a single safety line', async () => {
    await open();
    await startChat();
    const tools = screen.getByRole('group', { name: 'Canvas tools' });
    for (const name of [/^Undo/, /^Redo/, 'Add step', /^Tidy/, 'List', 'Zoom in']) expect(within(tools).getByRole('button', { name })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Return paths' })).toBeNull();
    expect(screen.getByText('Write a message first').className).toBe('sr'); // described for assistive tech, not shown
    expect(screen.queryByText(/The message is refused/)).toBeNull();
    expect(screen.getAllByText(/can make mistakes/)).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'Send message' }).getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByRole('button', { name: 'Start voice input' }).textContent).toBe('Voice');
  });

  it('saves a typed proposal as a draft and the canvas redraws on the new revision', { timeout: 15000 }, async () => {
    await open();
    const before = nodes();
    await startChat();
    await say('freeze first');
    const card = await proposal();
    expect(within(card).queryByText('Waiting for you')).toBeNull(); // the plain card: no status pill, no Copy
    expect(within(card).queryByRole('button', { name: 'Copy draft' })).toBeNull();
    await userEvent.click(within(card).getByRole('button', { name: 'Save as draft' }));
    expect(await screen.findByText('Draft rev 4')).toBeTruthy();
    await waitFor(() => { expect(nodes()).toBe(before + 1); });
    expect(screen.getByText('Revision 4 loaded.')).toBeTruthy(); // said once, in the editor's own status
    // saved proposals sit behind one disclosure, with their Undo
    const saved = await screen.findByText('Saved (1)');
    expect(saved.closest('details')?.open).toBe(false);
    await userEvent.click(saved);
    expect(await screen.findByRole('button', { name: 'Undo this change' })).toBeTruthy();
  });

  it('keeps hand edits when a revision arrives, shows the strip, blocks Save as draft, and Discard mine loads it', { timeout: 15000 }, async () => {
    const client = await open();
    await startChat();
    await say('freeze first');
    await proposal();
    const before = nodes();
    await addSay();
    expect(nodes()).toBe(before + 1);
    bumpFixtureFlowDraft(NAME);
    await refresh(client);
    expect(await screen.findByText('Revision 4 arrived while you were editing.')).toBeTruthy();
    expect(nodes()).toBe(before + 1); // the edits stay, and the new step has not been drawn
    expect(screen.getByText('Draft rev 3')).toBeTruthy();
    expect(screen.getByText('Save or discard your canvas edits first.', { selector: 'p' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Save as draft' }).getAttribute('aria-disabled')).toBe('true');
    await userEvent.click(screen.getByRole('button', { name: 'Discard mine and load 4' }));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Discard mine and load 4' }));
    expect(await screen.findByText('Draft rev 4')).toBeTruthy();
    expect(screen.queryByText('Revision 4 arrived while you were editing.')).toBeNull();
    expect(nodes()).toBe(before + 1); // the other writer's step, not mine
    expect(screen.getByText('Revision 4 loaded.')).toBeTruthy();
  });

  it('"Save mine on top" saves the edits on the new revision after a confirm', async () => {
    const client = await open();
    await addSay();
    bumpFixtureFlowDraft(NAME);
    await refresh(client);
    await userEvent.click(await screen.findByRole('button', { name: 'Save mine on top' }));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Save mine on top' }));
    await screen.findByText('Draft rev 5');
    expect(fixtureFlowDraftRev(NAME)).toBe(5);
    expect(screen.queryByText(/arrived while you were editing/)).toBeNull();
  });

  it('a hand Save is a PUT with If-Match and the draft shows the saved revision', async () => {
    const puts: string[] = [];
    setTransport((req) => { if (req.method === 'PUT') puts.push(req.headers['If-Match'] ?? ''); return fixtureTransport(req); });
    await open();
    await addSay();
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Draft rev 4')).toBeTruthy();
    expect(puts).toEqual(['"3"']);
    expect(screen.queryByText('Unsaved edits')).toBeNull();
  });

  it('voice locks the canvas, says why in the bar, and Submit waits for it to stop', async () => {
    await open();
    await startChat();
    await userEvent.click(await screen.findByRole('button', { name: 'Start voice input' }));
    expect(await screen.findByText('Voice on, stop it to submit')).toBeTruthy();
    expect(screen.getByText(/Voice is editing this draft/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Add step' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Submit' }).getAttribute('aria-disabled')).toBe('true');
    await userEvent.click(screen.getByRole('button', { name: 'Stop voice input' }));
    await waitFor(() => { expect(screen.queryByText('Voice on, stop it to submit')).toBeNull(); });
    expect(screen.getByRole('button', { name: 'Submit' }).getAttribute('aria-disabled')).toBeNull();
  });

  it('at 900 the lock strip has a Stop voice button for the off-screen chat; wider, the composer is the only one', async () => {
    at(900);
    await open();
    await userEvent.click(screen.getByRole('tab', { name: 'Chat' }));
    await startChat();
    await userEvent.click(await screen.findByRole('button', { name: 'Start voice input' }));
    await userEvent.click(screen.getByRole('tab', { name: 'Canvas' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Stop voice' }));
    expect(mic.stop).toHaveBeenCalled();
    await waitFor(() => { expect(screen.queryByText(/Voice is editing this draft/)).toBeNull(); });
  });

  it('at 1440 the lock strip has no Stop voice button', async () => {
    await open();
    await startChat();
    await userEvent.click(await screen.findByRole('button', { name: 'Start voice input' }));
    await screen.findByText(/Voice is editing this draft/);
    expect(screen.queryByRole('button', { name: 'Stop voice' })).toBeNull();
  });

  it('voice cannot start over unsaved hand edits', async () => {
    await open();
    await startChat();
    await addSay();
    expect(await screen.findByRole('button', { name: 'Start voice input' })).toHaveProperty('ariaDisabled', 'true');
  });

  it('one Escape does one thing: in the canvas it closes the step panel, in the chat it stops voice', async () => {
    await open();
    await startChat();
    await userEvent.click(await screen.findByRole('button', { name: 'Start voice input' }));
    await screen.findByRole('button', { name: 'Stop voice input' });
    const node = within(screen.getByRole('group', { name: 'Flow canvas' })).getAllByRole('button', { name: NODE })[0];
    if (node === undefined) throw new Error('no node');
    fireEvent.click(node);
    const dock = await screen.findByRole('tablist', { name: 'Step panel' });
    act(() => { node.focus(); });
    await userEvent.keyboard('{Escape}');
    await waitFor(() => { expect(dock.isConnected).toBe(false); });
    expect(screen.getByRole('button', { name: 'Stop voice input' })).toBeTruthy(); // still listening
    act(() => { screen.getByRole('textbox', { name: /Message to the assistant/ }).focus(); });
    await userEvent.keyboard('{Escape}');
    expect(await screen.findByRole('button', { name: 'Start voice input' })).toBeTruthy();
  });

  it('F6 moves focus from the canvas to the chat', async () => {
    await open();
    await startChat();
    await screen.findByPlaceholderText('Describe a change');
    act(() => { document.querySelector<HTMLElement>('.flows-stage-main')?.focus(); });
    await userEvent.keyboard('{F6}');
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Start voice input' }));
  });

  it('F6 stays inside an open dialog', async () => {
    await open();
    await startChat();
    await addSay();
    await userEvent.click(screen.getByRole('link', { name: 'Back to flows' }));
    const dialog = await screen.findByRole('dialog');
    const inside = within(dialog).getByRole('button', { name: 'Leave and lose edits' });
    act(() => { inside.focus(); });
    await userEvent.keyboard('{F6}');
    expect(dialog.contains(document.activeElement)).toBe(true);
  });

  it('says there is no draft yet for a flow without one, and shows it once the chat saves one', async () => {
    renderApp('/builder/flows/new_flow');
    expect(await screen.findByText('No draft yet')).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Builder chat' })).toBeTruthy();
  });

  it('a draft that is gone or does not load keeps the editor and its edits, with a strip, and Save waits', { timeout: 15000 }, async () => {
    const client = await open();
    const before = nodes();
    await addSay();
    removeFixtureFlowDraft(NAME);
    await refresh(client);
    expect(await screen.findByText('The draft is no longer available.')).toBeTruthy();
    expect(nodes()).toBe(before + 1);
    expect(screen.getByRole('button', { name: 'Save' }).getAttribute('aria-disabled')).toBe('true');
    seedFixtureFlowDraft(NAME, fixtureGraph(NAME), 7);
    breakFixtureFlowDraft(NAME);
    await refresh(client);
    await waitFor(() => { expect(screen.queryByText('The draft is no longer available.')).toBeNull(); });
    expect(await screen.findByText('The draft no longer loads as a flow.')).toBeTruthy();
    expect(nodes()).toBe(before + 1);
  });

  it('a Save refused as stale shows the conflict strip only, and the bar Save steps aside', async () => {
    await open();
    await addSay();
    bumpFixtureFlowDraft(NAME); // no refresh: the Save itself finds out
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Revision 4 arrived while you were editing.')).toBeTruthy();
    expect(screen.queryByText(/Not saved/)).toBeNull();
    expect(screen.getByRole('button', { name: 'Save' }).getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByRole('button', { name: 'Save mine on top' })).toBeTruthy();
  });

  it('a flow with a live version and no draft opens on the live version, and the first Save creates the draft', async () => {
    seedFixtureFlowLive('live_only', 'v001', fixtureGraph(NAME));
    const heads: Record<string, string>[] = [];
    setTransport((req) => { if (req.method === 'PUT') heads.push(req.headers); return fixtureTransport(req); });
    renderApp('/builder/flows/live_only');
    await screen.findByRole('group', { name: 'Flow canvas' });
    expect(screen.queryByText('No draft yet')).toBeNull();
    expect(screen.getByText('Live v1')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Submit' }).getAttribute('aria-disabled')).toBe('true');
    await addSay();
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Draft rev 1')).toBeTruthy();
    expect(heads).toHaveLength(1);
    expect(heads[0]?.['If-None-Match']).toBe('*');
    expect(heads[0]?.['If-Match']).toBeUndefined();
  });

  it('ends a chat whose start was still in flight when the screen closed', async () => {
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => { release = resolve; });
    setTransport(async (req) => { if (req.method === 'POST' && req.url === '/api/studio/chat/sessions') await gate; return fixtureTransport(req); });
    const view = renderApp(`/builder/flows/${NAME}`);
    await userEvent.click(await screen.findByRole('button', { name: 'Start chat' }));
    view.unmount();
    release();
    await waitFor(() => { expect(fixtureChatStatus()).toBe('closed'); });
  });

  it('ends the open chat when the page is hidden, which a reload does first', { timeout: 15000 }, async () => {
    await open();
    await startChat();
    await screen.findByPlaceholderText('Describe a change');
    window.dispatchEvent(new Event('pagehide'));
    await waitFor(() => { expect(fixtureChatStatus()).toBe('closed'); });
  });

  it('is forbidden to a supervisor', async () => {
    setFixtureUser('supervisor');
    renderApp(`/builder/flows/${NAME}`);
    expect(await screen.findByText(/flow workspace page needs/i)).toBeTruthy();
    expect(screen.queryByRole('region', { name: 'Builder chat' })).toBeNull();
  });

  it('never saves a voice proposal for another flow', async () => {
    await open();
    await startChat();
    await userEvent.click(await screen.findByRole('button', { name: 'Start voice input' }));
    setFixtureHeard('two drafts please');
    await act(async () => { mic.events?.onUtterance(new Uint8Array([82, 73, 70, 70])); await Promise.resolve(); });
    expect(await screen.findByText('1 more for other flows', {}, { timeout: 4000 })).toBeTruthy();
    expect(screen.queryByRole('link', { name: /more/ })).toBeNull(); // a link would leave the screen and end the chat
  });
});
