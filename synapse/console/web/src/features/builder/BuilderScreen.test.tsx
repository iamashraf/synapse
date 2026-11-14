import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { resetAssistantFixture, setFixtureAssistantUp } from '@/api/fixtures/assistant';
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
const say = async (text: string) => {
  await userEvent.type(await screen.findByRole('textbox', { name: /Message to the assistant/ }), text);
  await userEvent.click(screen.getByRole('button', { name: 'Send message' }));
};

describe('builder chat', () => {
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
    expect(within(card).getByText(/5 of 6 paths covered/)).toBeTruthy();
    expect(within(card).getByText(/1 problem found/)).toBeTruthy();
  });

  it('refuses a message with a card number and says why', async () => {
    await open();
    await say('card 4111 1111 1111 1111');
    expect(await screen.findByText(/looks like it holds a card number/)).toBeTruthy();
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
  });

  it('blocks Accept with no change picked and rejects a proposal', async () => {
    await open();
    await say('freeze first');
    const card = await screen.findByRole('article');
    for (const box of within(card).getAllByRole('checkbox')) await userEvent.click(box);
    expect(within(card).getByRole('button', { name: 'Save as draft' }).getAttribute('aria-disabled')).toBe('true');
    await userEvent.click(within(card).getByRole('button', { name: 'Reject proposal' }));
    expect(await screen.findByText('Proposal rejected.')).toBeTruthy();
    await waitFor(() => { expect(within(screen.getByRole('article')).getByText('Rejected')).toBeTruthy(); });
  });

  it('shows why an invalid proposal cannot be saved and offers no Accept', async () => {
    await open();
    await say('invalid please');
    expect(await screen.findByText('This tool is not in the catalogue.')).toBeTruthy();
    const bad = screen.getAllByRole('article').find((a) => within(a).queryByText('Not valid'));
    if (!bad) throw new Error('no invalid proposal');
    expect(within(bad).queryByRole('button', { name: 'Save as draft' })).toBeNull();
  });

  it('says the assistant is down in plain words and recovers on Try again', async () => {
    setFixtureAssistantUp(false);
    renderApp('/builder');
    expect(await screen.findByText('The assistant is not running.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Start chat' })).toBeNull();
    setFixtureAssistantUp(true);
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('button', { name: 'Start chat' })).toBeTruthy();
  });

  it('shows an error with a retry when the status call fails', async () => {
    setTransport((request) => fixtureTransport(request.url === '/api/assistant/status' ? { ...request, scenario: 'error' } : request));
    renderApp('/builder');
    expect(await screen.findByText('Could not check the assistant.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
  });

  it('shows the loading state', async () => {
    setTransport((request) => fixtureTransport(request.url === '/api/assistant/status' ? { ...request, scenario: 'hang' } : request));
    renderApp('/builder');
    expect(await screen.findByRole('status', { name: 'Checking the assistant' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Start chat' })).toBeNull();
  });

  it.each(['supervisor', 'agent'] as const)('hides the builder from a %s: no screen, no nav link, no composer', async (role) => {
    setFixtureUser(role);
    renderApp('/builder');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(screen.queryByRole('link', { name: 'Builder chat' })).toBeNull();
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Start chat' })).toBeNull();
  });

  it('shows the nav link to an admin', async () => {
    renderApp('/builder');
    expect(await screen.findByRole('link', { name: 'Builder chat' })).toBeTruthy();
  });
});
