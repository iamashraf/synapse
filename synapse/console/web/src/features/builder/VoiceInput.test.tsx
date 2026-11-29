import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { resetAssistantFixture, setFixtureHeard } from '@/api/fixtures/assistant';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import type * as MicModule from './voice/mic';
import type { MicEvents } from './voice/mic';

/** The fake microphone: tests speak through `events`, and `stop` records the release. */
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

  it('drops an empty transcript', async () => {
    await start();
    await speak('   ');
    expect(screen.queryByRole('log', { name: 'Conversation' })).toBeNull();
    expect(screen.getByText('No messages yet')).toBeTruthy();
  });

  it('stops and releases the microphone on click and on leaving the page', async () => {
    await start();
    await userEvent.click(await screen.findByRole('button', { name: 'Stop voice input' }));
    expect(mic.stop).toHaveBeenCalledTimes(1);
    await userEvent.click(await screen.findByRole('button', { name: 'Start voice input' }));
    await screen.findByRole('button', { name: 'Stop voice input' });
    await userEvent.click(screen.getByRole('button', { name: 'New chat' }));
    await waitFor(() => { expect(mic.stop).toHaveBeenCalledTimes(2); });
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

  it('is not offered once the chat has ended', async () => {
    await start();
    await speak('over the cap');
    await within(await log()).findByText(/spend cap/);
    expect(mic.stop).toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Start voice input' }).getAttribute('aria-disabled')).toBe('true');
  });
});
