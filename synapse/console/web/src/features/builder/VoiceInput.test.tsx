import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { resetAssistantFixture, setFixtureAcceptFails, setFixtureHeard } from '@/api/fixtures/assistant';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import type * as MicModule from './voice/mic';
import type { MicEvents } from './voice/mic';
import { undoText } from './components/ProposalCard';
import type { Proposal } from '@/api';

const mic = vi.hoisted(() => ({ events: null as MicEvents | null, stop: vi.fn(), fail: null as string | null }));
vi.mock('./voice/mic', async (real) => {
  const actual = await real<typeof MicModule>();
  return {
    ...actual,
    openMic: vi.fn((events: MicEvents) => {
      if (mic.fail !== null) return Promise.reject(new actual.MicError(mic.fail as 'denied'));
      mic.events = events;
      return Promise.resolve({ stop: mic.stop });
    }),
  };
});

beforeEach(() => {
  resetAssistantFixture();
  setTransport(fixtureTransport);
  setFixtureUser('admin');
  mic.events = null; mic.stop.mockClear(); mic.fail = null;
});

const start = async () => {
  renderApp('/builder');
  await userEvent.click(await screen.findByRole('button', { name: 'Start chat' }));
  await userEvent.click(await screen.findByRole('button', { name: 'Start voice input' }));
};
const speak = async (heard: string) => {
  setFixtureHeard(heard);
  await act(async () => { mic.events?.onUtterance(new Uint8Array([82, 73, 70, 70])); await Promise.resolve(); });
};
const log = () => screen.findByRole('log', { name: 'Conversation' });

describe('builder voice input', () => {
  it('shows the privacy hint whether voice is off or on', async () => {
    renderApp('/builder');
    await userEvent.click(await screen.findByRole('button', { name: 'Start chat' }));
    expect(await screen.findByText(/Audio is not stored/)).toBeTruthy();
    await userEvent.click(await screen.findByRole('button', { name: 'Start voice input' }));
    await screen.findByRole('button', { name: 'Stop voice input' });
    expect(screen.getByText(/Audio is not stored/)).toBeTruthy();
  });

  it('asks for the microphone only on click and says it is listening', async () => {
    renderApp('/builder');
    await userEvent.click(await screen.findByRole('button', { name: 'Start chat' }));
    const { openMic } = await import('./voice/mic');
    expect(openMic).not.toHaveBeenCalled();
    await userEvent.click(await screen.findByRole('button', { name: 'Start voice input' }));
    const button = await screen.findByRole('button', { name: 'Stop voice input' });
    expect(button.getAttribute('aria-pressed')).toBe('true');
    expect(within(screen.getByRole('status', { name: 'Voice input' })).getByText(/Listening/)).toBeTruthy();
  });

  it('sends each utterance as a normal chat message and shows both sides', async () => {
    await start();
    await speak('add a step to check the balance');
    const thread = await log();
    expect(await within(thread).findByText('add a step to check the balance')).toBeTruthy();
    expect(within(thread).getByText('I drafted a change for: add a step to check the balance')).toBeTruthy();
    await speak('make the refusal go to a person');
    expect(await within(thread).findByText('make the refusal go to a person')).toBeTruthy();
  });

  it('holds utterances while the assistant works instead of sending them', async () => {
    await start();
    await speak('hold the answer');
    const thread = await log();
    await within(thread).findByText('hold the answer');
    await speak('then rename it');
    expect(await screen.findByText(/1 waiting/)).toBeTruthy();
    expect(within(thread).queryByText('then rename it')).toBeNull();
  });

  it('drops an empty transcript and says it missed that', async () => {
    await start();
    await speak('   ');
    expect(await screen.findByText('Missed that. Say it again.')).toBeTruthy();
    expect(screen.queryByRole('log', { name: 'Conversation' })).toBeNull();
    expect(screen.getByText('No messages yet')).toBeTruthy();
  });

  it('waits past the console deadline, and says voice input is down (not missed) when no answer comes', async () => {
    const timeouts = vi.spyOn(AbortSignal, 'timeout');
    setTransport(async (req) => {
      if (req.url.endsWith('/api/studio/chat/transcribe')) throw new TypeError('Failed to fetch');
      return fixtureTransport(req);
    });
    await start();
    await speak('anything');
    expect(await screen.findByText(/voice input is not available right now/)).toBeTruthy();
    expect(timeouts).toHaveBeenLastCalledWith(90_000); // the console gives Whisper 45 s: the browser must not give up first
    timeouts.mockRestore();
  });

  it('stops and releases the microphone on click and on leaving the page', async () => {
    await start();
    await userEvent.click(await screen.findByRole('button', { name: 'Stop voice input' }));
    expect(mic.stop).toHaveBeenCalledTimes(1);
    await userEvent.click(await screen.findByRole('button', { name: 'Start voice input' }));
    await screen.findByRole('button', { name: 'Stop voice input' });
    await userEvent.click(screen.getByRole('button', { name: 'End chat' }));
    await waitFor(() => { expect(mic.stop).toHaveBeenCalledTimes(2); });
  });

  it('starts listening under StrictMode, which mounts twice (found in a real browser)', async () => {
    const { render } = await import('@testing-library/react');
    const { StrictMode } = await import('react');
    const { VoiceControl } = await import('./voice/VoiceControl');
    render(<StrictMode><VoiceControl waiting={0} onText={() => undefined} /></StrictMode>);
    await userEvent.click(screen.getByRole('button', { name: 'Start voice input' }));
    expect(await screen.findByRole('button', { name: 'Stop voice input' })).toBeTruthy();
    expect(mic.stop).not.toHaveBeenCalled();
  });

  it('stops with Escape', async () => {
    await start();
    await screen.findByRole('button', { name: 'Stop voice input' });
    await userEvent.keyboard('{Escape}');
    expect(mic.stop).toHaveBeenCalledTimes(1);
  });

  it('says how to allow the microphone when it is blocked', async () => {
    mic.fail = 'denied';
    await start();
    expect(await screen.findByText(/Microphone access is blocked/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Start voice input' }).getAttribute('aria-pressed')).toBe('false');
  });

  it('stops and says so when the server has no voice input set up; typing still works', async () => {
    await start();
    setFixtureHeard(null);
    await act(async () => { mic.events?.onUtterance(new Uint8Array([1])); await Promise.resolve(); });
    expect(await screen.findByText(/Voice input is not set up on this server/)).toBeTruthy();
    expect(mic.stop).toHaveBeenCalled();
    expect(screen.getByRole('textbox', { name: /Message to the assistant/ })).toBeTruthy();
  });

  it('saves each valid proposal into the draft while voice is on, and says nothing is published', async () => {
    await start();
    expect(await screen.findByText(/Voice is on: each valid proposal is saved as a draft/)).toBeTruthy();
    await speak('add a step to check the balance');
    const card = await screen.findByRole('article');
    expect(await within(card).findByText('Saved as draft')).toBeTruthy();
    expect(within(card).getByText('steps.greet.prompt')).toBeTruthy();
    expect(within(card).queryByRole('button', { name: 'Save as draft' })).toBeNull();
  });

  // two proposal polls (3 s each) pass before both cards show
  it('does not save an invalid proposal, and leaves typed-chat proposals for a click', { timeout: 15000 }, async () => {
    renderApp('/builder');
    await userEvent.click(await screen.findByRole('button', { name: 'Start chat' }));
    fireEvent.change(await screen.findByRole('textbox', { name: /Message to the assistant/ }), { target: { value: 'freeze first' } });
    await userEvent.click(screen.getByRole('button', { name: 'Send message' }));
    const typed = await screen.findByRole('article');
    await within(typed).findByText('Waiting for you');
    await userEvent.click(screen.getByRole('button', { name: 'Start voice input' }));
    await speak('make it invalid');
    await waitFor(() => { expect(screen.getAllByRole('article')).toHaveLength(2); });
    expect(within(typed).getByText('Waiting for you')).toBeTruthy(); // seen before voice started: still the admin's click
    const [, invalid] = screen.getAllByRole('article');
    expect(invalid && within(invalid).getByText('Not valid')).toBeTruthy();
  });

  // a proposal is a whole body: a typed key the model left out comes back as a removal, which must not be saved unseen
  it('leaves a proposal that removes typed flow content (state, set, when, a call step) for a click', async () => {
    const seen: string[] = [];
    setTransport((req) => { if (req.method === 'POST') seen.push(req.url.replace(/\?.*/, '')); return fixtureTransport(req); });
    await start();
    await speak('lower the turns but drop state');
    await within(await log()).findByText('lower the turns but drop state');
    await speak('next change');
    await within(await log()).findByText('next change', {}, { timeout: 8000 });
    expect(seen).toContain('/api/studio/chat/sessions/s1/proposals/p1/accept');
    expect(seen).not.toContain('/api/studio/chat/sessions/s1/proposals/p5/accept');
    const typed = screen.getAllByRole('article').find((a) => within(a).queryByText('card_kind_line') !== null);
    expect(typed && within(typed).getByText('Waiting for you')).toBeTruthy();
    expect(typed && within(typed).getByText(/This removes or changes typed flow content \(state\)/)).toBeTruthy();
    expect(screen.getByText(/Not saved automatically: the proposal for card_kind_line removes or changes typed flow content/).closest('[role=status]')).toBeTruthy();
  }, 20000);

  it('offers undo on a saved change, as a normal chat turn', async () => {
    await start();
    await speak('add a step to check the balance');
    const card = await screen.findByRole('article');
    await within(card).findByText('Saved as draft');
    await userEvent.click(within(card).getByRole('button', { name: 'Undo this change' }));
    const thread = await log();
    expect(await within(thread).findByText(/^Undo the change you saved to card-lost/)).toBeTruthy();
    expect(within(thread).getAllByText(/steps\.greet\.prompt back to "Say hello\."; remove steps\.block\.tool; restore steps\.old_check/).length).toBeGreaterThan(0);
  });

  it('saves the last proposal before the next spoken turn goes, so each turn builds on the saved draft', async () => {
    const seen: string[] = [];
    setTransport((req) => { if (req.method === 'POST') seen.push(req.url.replace(/\?.*/, '')); return fixtureTransport(req); });
    await start();
    await speak('add a step to check the balance');
    await within(await log()).findByText('add a step to check the balance');
    await speak('then rename it');
    await within(await log()).findByText('then rename it', {}, { timeout: 8000 });
    const posts = seen.filter((u) => u.includes('/sessions/s1/'));
    expect(posts.indexOf('/api/studio/chat/sessions/s1/proposals/p1/accept')).toBeGreaterThan(-1);
    expect(posts.indexOf('/api/studio/chat/sessions/s1/proposals/p1/accept')).toBeLessThan(posts.lastIndexOf('/api/studio/chat/sessions/s1/messages'));
  }, 15000);

  it('skips a proposal whose save fails, says so, and keeps listening', async () => {
    setFixtureAcceptFails('p1');
    await start();
    await speak('two drafts please');
    await screen.findByText(/Could not save the proposal for card-lost automatically/, {}, { timeout: 8000 });
    const [failed, saved] = screen.getAllByRole('article');
    expect(failed && within(failed).getByText('Waiting for you')).toBeTruthy();
    expect(saved && await within(saved).findByText('Saved as draft')).toBeTruthy();
    await speak('next change');
    expect(await within(await log()).findByText('next change', {}, { timeout: 8000 })).toBeTruthy();
  }, 20000);

  it('never calls a publish, approve, reject or confirm route', async () => {
    const seen: string[] = [];
    setTransport((req) => { seen.push(`${req.method} ${req.url}`); return fixtureTransport(req); });
    await start();
    await speak('add a step to check the balance');
    await within(await screen.findByRole('article')).findByText('Saved as draft');
    await speak('undo that');
    await within(await log()).findByText('undo that');
    expect(seen.filter((s) => /publish|approve|reject|confirm|gate|submit|activate/.test(s))).toEqual([]);
    expect(seen.some((s) => s.startsWith('POST /api/studio/chat/sessions/s1/proposals/p1/accept'))).toBe(true);
  });

  it('is not offered once the chat has ended', async () => {
    await start();
    await speak('over the cap');
    await within(await log()).findByText(/spend cap/);
    expect(mic.stop).toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Start voice input' }).getAttribute('aria-disabled')).toBe('true');
  });
});

describe('undoText', () => {
  const proposal = (before: unknown): Proposal => ({
    id: 'p1', kind: 'flow', name: 'card-lost', baseRev: 3, risk: 'R0', class: 'R0', riskRaising: false, status: 'accepted', issues: [],
    diff: { changes: [{ id: 'c0', path: 'steps.greet.prompt', before, after: 'x' }] },
  } as unknown as Proposal);

  it('puts every value back exactly', () => {
    expect(undoText(proposal('Say hello.'))).toBe('Undo the change you saved to card-lost. Put back: steps.greet.prompt back to "Say hello.".');
  });

  it('refuses rather than restore a value it would have to cut', () => {
    expect(undoText(proposal('x'.repeat(300)))).toBeNull();
  });
});
