import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setFixtureLatency, setFixtureUser } from '@/api/fixtures/control';
import { testQueryClient } from '@/test/helpers';
import { ParamsProvider, RouterProvider, ToastProvider } from '@/ui';
import { allFixtureWire, fixtureControl, resetQualityFixtures } from './fixtureApi';
import QualityReviewScreen from './QualityReviewScreen';

let client: QueryClient;
function mount(cid = 'q-1001') {
  window.history.replaceState(null, '', `/quality/${cid}`);
  render(
    <QueryClientProvider client={(client = testQueryClient())}>
      <RouterProvider>
        <ToastProvider>
          <ParamsProvider pattern="/quality/:cid" params={{ cid }}><QualityReviewScreen /></ParamsProvider>
        </ToastProvider>
      </RouterProvider>
    </QueryClientProvider>,
  );
}
const items = ['Verification respected', 'On policy', 'Answer grounded', 'Task moved forward', 'Tone'];
const group = (name: string) => screen.getByRole('radiogroup', { name });
const pick = (name: string, score: string) => userEvent.click(within(group(name)).getByRole('radio', { name: score }));
const scoreAll = async () => { for (const item of items) await pick(item, item === items[0] ? 'Partly' : 'Yes'); };
const save = () => screen.getByRole('button', { name: /Save score|Saving/ });

beforeEach(() => { setFixtureUser('supervisor'); resetQualityFixtures(); setFixtureLatency(0); });

describe('quality review', () => {
  it('shows the transcript through the shared Transcript, as text, with caller text marked', async () => {
    mount();
    const log = await screen.findByRole('log');
    expect(within(log).getAllByText(/Untrusted text/).length).toBeGreaterThan(0);
    expect(log.querySelector('img')).toBeNull();
    expect(within(log).getByText(/<img src=x onerror=alert\(1\)>/)).toBeTruthy();
    expect(screen.getByText('Caller text, untrusted')).toBeTruthy();
    expect(screen.getByText('Card numbers and PINs are hidden')).toBeTruthy();
    expect(screen.getByText('Opening this review is recorded in the audit log.')).toBeTruthy();
    expect(screen.getByText('Audited')).toBeTruthy();
  });

  it('shows signals, timings, actions and the AI verdict without pre-filling the score', async () => {
    mount();
    await screen.findByRole('log');
    expect(screen.getByText('Sentiment rising')).toBeTruthy();
    expect(screen.getByText('mystery_signal')).toBeTruthy();
    expect(screen.getByText('lookup_fee')).toBeTruthy();
    expect(screen.getByText('Refused')).toBeTruthy();
    expect(screen.getByText('AI written, may err')).toBeTruthy();
    expect(screen.getByText(/Quoted a fee before checking the schedule/)).toBeTruthy();
    for (const item of items) expect(within(group(item)).getAllByRole('radio').every((r) => r.getAttribute('aria-checked') === 'false')).toBe(true);
  });

  it('has five radiogroups of Yes, Partly, No and moves with the arrow keys', async () => {
    mount();
    await screen.findByRole('log');
    for (const item of items) expect(within(group(item)).getAllByRole('radio').map((r) => r.textContent)).toEqual(['Yes', 'Partly', 'No']);
    await pick('Tone', 'Yes');
    await userEvent.keyboard('{ArrowRight}');
    expect(within(group('Tone')).getByRole('radio', { name: 'Partly' }).getAttribute('aria-checked')).toBe('true');
  });

  it('enables Save only when all five are scored, then locks, then shows the server copy', async () => {
    setFixtureLatency(60);
    mount();
    await screen.findByRole('log');
    expect(save().getAttribute('aria-disabled')).toBe('true');
    await scoreAll();
    expect(save().getAttribute('aria-disabled')).toBeNull();
    await userEvent.type(screen.getByRole('textbox', { name: 'Comment on On policy' }), 'Card 12345678 was read out');
    await userEvent.click(save());
    expect((await screen.findByRole('button', { name: /Saving/ }))).toBeTruthy();
    expect((group('Tone').closest('fieldset'))?.disabled).toBe(true);
    await screen.findByText(/Scored by Sol Supervisor/);
    expect(screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Comment on On policy' }).value).toBe('Card [number hidden] was read out');
    expect(group('Tone').closest('fieldset')?.disabled).toBe(false);
    expect(within(group('Verification respected')).getByRole('radio', { name: 'Partly' }).getAttribute('aria-checked')).toBe('true');
  });

  it('Try again after a failed save sends the same score again', async () => {
    mount();
    await screen.findByRole('log');
    await scoreAll();
    fixtureControl.putFail = true;
    await userEvent.click(save());
    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }));
    await screen.findByText(/Scored by Sol Supervisor/);
  });

  it('keeps my edits behind a banner when someone else scored first', async () => {
    mount();
    await screen.findByRole('log');
    await scoreAll();
    await userEvent.type(screen.getByRole('textbox', { name: 'Comment on Tone' }), 'my words');
    fixtureControl.conflict = true;
    await userEvent.click(save());
    expect(await screen.findByText(/Someone else scored this call while you were reading/)).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toMatch(/Someone else scored/);
    await waitFor(() => { expect(within(group('Tone')).getByRole('radio', { name: 'No' }).getAttribute('aria-checked')).toBe('true'); });
    await userEvent.click(screen.getByText('Your edits'));
    expect(screen.getByText('my words')).toBeTruthy();
  });

  it('becomes read-only when the server refuses the save as own call', async () => {
    mount();
    await screen.findByRole('log');
    await scoreAll();
    fixtureControl.putForbidden = true;
    await userEvent.click(save());
    expect(await screen.findByText('You handled this call, so someone else must score it')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Save score/ })).toBeNull();
  });

  it('is read-only with the exact reason on an own call', async () => {
    fixtureControl.readOnly = 'own_call';
    mount();
    await screen.findByRole('log');
    expect(screen.getByText('You handled this call, so someone else must score it')).toBeTruthy();
    expect(screen.getByText('Not scored yet')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Save score/ })).toBeNull();
    expect(screen.queryByRole('radiogroup')).toBeNull();
  });

  it('shows read-only scores and comments on a reviewed call', async () => {
    fixtureControl.readOnly = 'role';
    mount('q-1005');
    expect(await screen.findByText('Your role can read scores but not give them')).toBeTruthy();
    expect(screen.getByText(/Scored by Ana/)).toBeTruthy();
    expect(screen.getByText('Guard hold was not explained.')).toBeTruthy();
  });

  it('shows no verdict panel in the agent view', async () => {
    fixtureControl.agentView = true;
    mount();
    await screen.findByRole('log');
    expect(screen.queryByText('Quality agent verdict')).toBeNull();
    expect(screen.queryByText('No quality agent verdict exists yet')).toBeNull();
    expect(screen.getByText('Your role can read scores but not give them')).toBeTruthy();
  });

  it('says when no quality agent verdict exists, and the score still works', async () => {
    fixtureControl.noVerdict = true;
    mount();
    expect(await screen.findByText('No quality agent verdict exists yet')).toBeTruthy();
    await scoreAll();
    expect(save().getAttribute('aria-disabled')).toBeNull();
  });

  it('links the trace in a new tab, or says there is none', async () => {
    mount();
    const link = await screen.findByRole('link', { name: /Open trace/ });
    expect(link.getAttribute('target')).toBe('_blank');
    expect(link.getAttribute('rel')).toBe('noopener noreferrer');
  });

  it.each(['javascript:alert(1)', 'JaVaScRiPt:alert(1)', 'data:text/html,x', '//evil.test/t'])('refuses a trace_url of %s', async (url) => {
    fixtureControl.traceUrl = url;
    mount();
    expect(await screen.findByText('No trace for this call')).toBeTruthy();
    expect(screen.queryByRole('link', { name: /Open trace/ })).toBeNull();
  });

  it('says so when there is no trace', async () => {
    fixtureControl.noTrace = true;
    mount();
    expect(await screen.findByText('No trace for this call')).toBeTruthy();
    expect(screen.queryByRole('link', { name: /Open trace/ })).toBeNull();
  });

  it('shows an empty state for a call that is not available', async () => {
    fixtureControl.callMissing = true;
    mount();
    expect(await screen.findByText('This call is not available for review')).toBeTruthy();
    expect(screen.getByRole('link', { name: /Back to Quality/ })).toBeTruthy();
  });

  it('handles not wired, forbidden and error', async () => {
    fixtureControl.scenario = 'notWired';
    mount();
    expect(await screen.findByText('Quality review is not connected to the server yet')).toBeTruthy();
  });

  it('shows forbidden', async () => {
    fixtureControl.scenario = 'forbidden';
    mount();
    expect(await screen.findByText(/Quality review needs a supervisor/)).toBeTruthy();
  });

  it('shows an error with a reference', async () => {
    fixtureControl.scenario = 'error';
    mount();
    expect(await screen.findByText('Error ref e-7f31c2')).toBeTruthy();
  });
});

describe('fixtures', () => {
  it('hold no run of 6 or more digits', () => {
    expect(JSON.stringify(allFixtureWire())).not.toMatch(/\d{6,}/);
  });

  it('lets me go back without the leave dialog once the score is saved', async () => {
    mount();
    await screen.findByRole('log');
    await scoreAll();
    await userEvent.click(save());
    await screen.findByText(/Scored by Sol Supervisor/);
    await userEvent.click(screen.getByRole('link', { name: /Back|Calls/ }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(window.location.pathname).toBe('/quality');
  });

  it('keeps the review on screen and shows the error when a refetch fails', async () => {
    mount();
    await screen.findByRole('log');
    fixtureControl.scenario = 'error';
    await act(async () => { await client.invalidateQueries(); });
    expect(await screen.findByText('Error ref e-7f31c2')).toBeTruthy();
    expect(screen.getByRole('log')).toBeTruthy();
  });
});
