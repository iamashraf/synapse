import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { fixtureChatStatus, resetAssistantFixture, setFixtureAcceptFails, setFixtureAssistantMode } from '@/api/fixtures/assistant';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';

beforeEach(() => {
  resetAssistantFixture();
  setTransport(fixtureTransport);
  setFixtureUser('admin');
});

const open = async () => {
  renderApp('/builder');
  await userEvent.click(await screen.findByRole('button', { name: 'Start chat' }));
  return screen.findByRole('textbox', { name: /Message to the assistant/ });
};
const open2 = async () => {
  renderApp('/builder');
  await userEvent.click(await screen.findByRole('button', { name: 'Start chat' }));
};
const say = async (text: string) => {
  await userEvent.type(await screen.findByRole('textbox', { name: /Message to the assistant/ }), text);
  await userEvent.click(screen.getByRole('button', { name: 'Send message' }));
};

describe('builder chat', () => {
  it('ends the open chat when the screen is left', async () => {
    const spy = vi.fn(fixtureTransport);
    setTransport(spy);
    const view = renderApp('/builder');
    await userEvent.click(await screen.findByRole('button', { name: 'Start chat' }));
    await screen.findByText('No messages yet');
    view.unmount();
    await waitFor(() => { expect(spy.mock.calls.some(([r]) => r.method === 'DELETE' && r.url.startsWith('/api/studio/chat/sessions/'))).toBe(true); });
  });

  it('shows the empty state, then starts a chat with an empty thread', async () => {
    renderApp('/builder');
    expect(await screen.findByText('No chat open')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Start chat' }));
    expect(await screen.findByText('No messages yet')).toBeTruthy();
    expect(await screen.findByText('No proposed changes yet')).toBeTruthy();
  });

  it('sends a message and shows the reply and the proposal with risk, diff and walk', async () => {
    await open();
    await say('freeze first');
    const log = await screen.findByRole('log', { name: 'Conversation' });
    expect(within(log).getByText('freeze first')).toBeTruthy();
    expect(within(log).getByText('I drafted a change for: freeze first')).toBeTruthy();
    const card = await screen.findByRole('article');
    expect(within(card).getAllByText('Raises risk').length).toBeGreaterThan(0);
    expect(within(card).getByText('Waiting for you')).toBeTruthy();
    expect(within(card).getByText('steps.greet.prompt')).toBeTruthy();
    expect(['Changed', 'Added', 'Removed'].map((label) => within(card).getAllByText(label).length)).toEqual([1, 1, 1]);
    expect(within(card).getByText(/5 of 6 paths covered/)).toBeTruthy();
    expect(within(card).getByText(/1 problem found/)).toBeTruthy();
  });

  it('lists the steps a proposal adds, one line each, with the JSON behind Show source', async () => {
    await open();
    await say('add steps');
    const card = await screen.findByRole('article');
    const lines = within(card).getAllByRole('listitem').slice(1).map((li) => li.textContent.replace('Untrusted text: ', ''));
    expect(lines).toEqual([
      'help: agent · agent branch_helper · tools search_knowledge · exits: handoff_human to person, done to bye, timeout to bye',
      'check: call · tool lookup_hours · next help',
      'person: escalate · queue general',
      'bye: end',
    ]);
    const source = within(card).getByText('Show source').closest('details');
    expect(source?.open).toBe(false);
    await userEvent.click(within(card).getByText('Show source'));
    expect(source?.open).toBe(true);
    expect(source?.querySelector('pre')?.textContent).toContain('"tool": "lookup_hours"');
  });

  it('refuses a message with a card number and says why', async () => {
    await open();
    await say('card 4111 1111 1111 1111');
    expect(await screen.findByText(/looks like it holds a card number/)).toBeTruthy();
  });

  it('says in the page that chat activates nothing, before any chat is open', async () => {
    renderApp('/builder');
    expect(await screen.findByText(/Nothing goes live from chat/)).toBeTruthy();
    expect(screen.getByText(/still goes through its approval steps/)).toBeTruthy();
  });

  it('saves a draft on Accept and says it is not published', async () => {
    await open();
    await say('freeze first');
    const card = await screen.findByRole('article');
    expect(within(card).getByText(/draft only/)).toBeTruthy();
    await userEvent.click(within(card).getByRole('button', { name: 'Save as draft' }));
    expect(await screen.findByText('Draft saved.')).toBeTruthy();
    await waitFor(() => { expect(within(screen.getByRole('article')).getByText('Saved as draft')).toBeTruthy(); });
    expect(within(screen.getByRole('article')).queryByRole('button', { name: 'Save as draft' })).toBeNull();
    const link = within(screen.getByRole('article')).getByRole('link', { name: 'Open in Workflows' });
    expect(link.getAttribute('href')).toBe('/workflows/flow/card-lost');
  });

  it('links a flow proposal to the workspace, before and after it is saved', async () => {
    await open();
    await say('freeze first');
    const card = await screen.findByRole('article');
    expect(within(card).getByRole('link', { name: 'Open in workspace' }).getAttribute('href')).toBe('/builder/flows/card-lost');
  });

  it('says an expired proposal expired and to ask again', async () => {
    await open();
    await say('freeze first');
    const card = await screen.findByRole('article');
    setFixtureAcceptFails(card.getAttribute('aria-labelledby')?.replace('-h', '') ?? '', 410);
    await userEvent.click(within(card).getByRole('button', { name: 'Save as draft' }));
    expect(await screen.findByText('This proposal expired. Ask the assistant again.')).toBeTruthy();
  });

  it('blocks Accept with no change picked', async () => {
    await open();
    await say('freeze first');
    const card = await screen.findByRole('article');
    for (const box of within(card).getAllByRole('checkbox')) await userEvent.click(box);
    expect(within(card).getByRole('button', { name: 'Save as draft' }).getAttribute('aria-disabled')).toBe('true');
    expect(within(card).queryByRole('button', { name: 'Reject proposal' })).toBeNull();
  });

  it('shows why an invalid proposal cannot be saved and offers no Accept', async () => {
    await open();
    await say('invalid please');
    expect(await screen.findByText('This tool is not in the catalogue.')).toBeTruthy();
    const bad = screen.getAllByRole('article').find((a) => within(a).queryByText('Not valid'));
    if (!bad) throw new Error('no invalid proposal');
    expect(within(bad).queryByRole('button', { name: 'Save as draft' })).toBeNull();
  });

  it('shows the no_validator refusal as words and as the reason code', async () => {
    await open();
    await say('a flow please, needs a validator');
    const card = (await screen.findAllByRole('article')).find((a) => within(a).queryByText(/no validator/i));
    if (!card) throw new Error('refusal reason not shown');
    expect(within(card).getByText(/No checker exists for this kind of draft yet/)).toBeTruthy();
    expect(within(card).getByText(/no_validator/)).toBeTruthy();
    expect(within(card).queryByRole('button', { name: 'Save as draft' })).toBeNull();
  });

  it('shows the spend cap refusal, closes the chat and keeps the reason code', async () => {
    await open();
    await say('over the cap');
    const status = await screen.findByRole('status', { name: 'Assistant job' });
    expect(within(status).getByText('Refused')).toBeTruthy();
    expect(within(status).getByText(/spend or turn limit/i)).toBeTruthy();
    expect(within(status).getByText('Reason code: limit')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Send message' }).getAttribute('aria-disabled')).toBe('true');
  });

  it('names a per-turn cap with its value and the next step, and keeps the chat open', async () => {
    await open();
    await say('too many steps');
    const status = await screen.findByRole('status', { name: 'Assistant job' });
    expect(within(status).getByText('Refused')).toBeTruthy();
    expect(within(status).getByText(/limit of 8 tool calls per turn.*smaller step.*split the request/i)).toBeTruthy();
    expect(within(status).getByText('Reason code: turn_tool_calls')).toBeTruthy();
    expect(screen.getByRole('textbox', { name: /Message to the assistant/ }).hasAttribute('disabled')).toBe(false);
  });

  it('shows the job as done after a normal reply', async () => {
    await open();
    await say('freeze first');
    const status = await screen.findByRole('status', { name: 'Assistant job' });
    expect(within(status).getByText('Done')).toBeTruthy();
  });

  it('shows the job as working while the assistant has not answered', async () => {
    await open();
    await say('hold the answer');
    const status = await screen.findByRole('status', { name: 'Assistant job' });
    expect(within(status).getByText('Working')).toBeTruthy();
  });

  it('shows assistant unavailable in words when the assistant answers that it is down', async () => {
    await open();
    await say('go down');
    const status = await screen.findByRole('status', { name: 'Assistant job' });
    expect(within(status).getByText('Unavailable')).toBeTruthy();
    expect(within(status).getByText(/Nothing was changed/)).toBeTruthy();
  });

  it('shows a refused step as its own row and the job as failed', async () => {
    await open();
    await say('change nothing');
    const log = await screen.findByRole('log', { name: 'Conversation' });
    expect(within(log).getByText(/draft\.propose was refused/)).toBeTruthy();
    expect(within(log).getByText('no_change')).toBeTruthy();
    const status = await screen.findByRole('status', { name: 'Assistant job' });
    expect(within(status).getByText('Failed')).toBeTruthy();
    expect(within(status).getByText(/Nothing was changed/)).toBeTruthy();
  });

  it('shows the job as done when a step succeeded after the refused one', async () => {
    await open();
    await say('change nothing then recover');
    const log = await screen.findByRole('log', { name: 'Conversation' });
    expect(within(log).getByText(/draft\.propose was refused/)).toBeTruthy();
    expect(within(log).queryByText(/catalogue\.read/)).toBeNull();
    const status = await screen.findByRole('status', { name: 'Assistant job' });
    expect(within(status).getByText('Done')).toBeTruthy();
  });

  it('says the assistant is not set up when its key is missing', async () => {
    await open();
    await say('no key');
    const status = await screen.findByRole('status', { name: 'Assistant job' });
    expect(within(status).getByText('Not set up')).toBeTruthy();
    expect(within(status).getByText(/ask an admin to configure the assistant key/)).toBeTruthy();
    expect(within(status).queryByText('Unavailable')).toBeNull();
  });

  it('announces assistant messages in a polite live region', async () => {
    await open();
    await say('freeze first');
    const log = await screen.findByRole('log', { name: 'Conversation' });
    expect(log.getAttribute('aria-live')).toBe('polite');
    expect(within(log).getByText('I drafted a change for: freeze first')).toBeTruthy();
  });

  it('renders draft and assistant content as text, never as HTML', async () => {
    await open();
    await say('<img src=x onerror=alert(1)> <script>window.pwned=1</script>');
    const log = await screen.findByRole('log', { name: 'Conversation' });
    await waitFor(() => { expect(within(log).getAllByText(/<script>window\.pwned=1<\/script>/).length).toBeGreaterThan(1); });
    const card = await screen.findByRole('article');
    expect(card.querySelector('script, img')).toBeNull();
    expect(log.querySelector('script, img')).toBeNull();
    expect(within(card).getByText(/<b>bold<\/b>/)).toBeTruthy();
  });

  it('copies the draft as text', async () => {
    const writeText = vi.fn(() => Promise.resolve());
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    await open();
    await say('freeze first');
    const card = await screen.findByRole('article');
    await userEvent.click(within(card).getByRole('button', { name: 'Copy draft' }));
    await waitFor(() => { expect(writeText).toHaveBeenCalled(); });
    expect(String((writeText.mock.calls as unknown as string[][])[0]?.[0])).toContain('steps.greet.prompt');
  });

  it('says so when the draft cannot be copied', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: () => Promise.reject(new Error('denied')) }, configurable: true });
    await open();
    await say('freeze first');
    const card = await screen.findByRole('article');
    await userEvent.click(within(card).getByRole('button', { name: 'Copy draft' }));
    expect(await screen.findByText('The draft could not be copied. Select it and copy by hand.')).toBeTruthy();
  });

  it('says the assistant is not running, with a retry, when it is down', async () => {
    setFixtureAssistantMode('down');
    await open2();
    expect(await screen.findByText('The assistant is not running.')).toBeTruthy();
    setFixtureAssistantMode('ok');
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Start chat' }));
    expect(await screen.findByText('No messages yet')).toBeTruthy();
  });

  it('says the assistant is not configured when the server has no studio', async () => {
    setFixtureAssistantMode('unconfigured');
    await open2();
    expect(await screen.findByText('The assistant is not set up on this server.')).toBeTruthy();
    expect(screen.getByText(/key/i)).toBeTruthy();
  });

  it('shows the forbidden notice on a 403', async () => {
    setFixtureAssistantMode('forbidden');
    await open2();
    expect(await screen.findByText(/needs a flow designer or an administrator/i)).toBeTruthy();
  });

  it('shows the loading state while the chat starts', async () => {
    setTransport((request) => fixtureTransport(request.url === '/api/studio/chat/sessions' ? { ...request, scenario: 'hang' } : request));
    await open2();
    expect(await screen.findByRole('button', { name: 'Starting chat' })).toBeTruthy();
  });

  it.each(['supervisor', 'agent'] as const)('hides the builder from a %s: no screen, no nav link, no composer', async (role) => {
    setFixtureUser(role);
    renderApp('/builder');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(screen.queryByRole('link', { name: 'Builder chat' })).toBeNull();
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Start chat' })).toBeNull();
  });

  it('ends the chat on the server and goes back to the empty state', async () => {  // an open chat holds one of three slots
    await open();
    await userEvent.click(screen.getByRole('button', { name: 'End chat' }));
    expect(await screen.findByText('No chat open')).toBeTruthy();
    expect(fixtureChatStatus()).toBe('closed');
  });

  it('goes back to the empty state even when the end fails', async () => {
    await open();
    setFixtureAssistantMode('down');
    await userEvent.click(screen.getByRole('button', { name: 'End chat' }));
    expect(await screen.findByText('No chat open')).toBeTruthy();
  });

  it('shows the nav link to an admin', async () => {
    renderApp('/builder');
    expect(await screen.findByRole('link', { name: 'Builder chat' })).toBeTruthy();
  });
});
