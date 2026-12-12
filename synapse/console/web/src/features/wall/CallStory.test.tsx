import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { parseCallDetail, setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { angryDetail, angryExplain } from '@/api/fixtures/story';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderWithProviders } from '@/test/helpers';
import { CallStory } from './CallStory';
import { wallTestIds } from './testIds';
import detLoans from './fixtures/det-loans.json?raw';
import exLoans from './fixtures/ex-loans.json?raw';

const scroll = vi.fn();
beforeEach(() => {
  setTransport(fixtureTransport);
  setFixtureUser('supervisor');
  scroll.mockClear();
  Element.prototype.scrollIntoView = scroll;
});
afterEach(() => { setTransport(fixtureTransport); Reflect.deleteProperty(Element.prototype, 'scrollIntoView'); });

async function show(body: unknown = angryDetail) {
  const call = parseCallDetail(body);
  renderWithProviders(<CallStory call={call} turns={call.transcript} />);
  await screen.findByTestId(wallTestIds.story);
}
const steps = () => screen.getAllByTestId(wallTestIds.storyStep);
function pickStep(i: number): void {
  const found = steps()[i];
  if (!found) throw new Error('no step');
  fireEvent.click(found);
}
const heading = () => screen.getByRole('heading', { level: 2, name: /^Step \d+ of/ });

describe('call story', () => {
  it('moves focus to the detail heading and scrolls it into view when a step is picked', async () => {
    await show();
    expect(document.activeElement).toBe(document.body); // never on load
    pickStep(1);
    expect(heading().textContent).toBe('Step 2 of 6: Caller is angry');
    expect(document.activeElement).toBe(heading());
    expect(scroll).toHaveBeenLastCalledWith({ block: 'nearest', behavior: 'smooth' });
    expect(steps()[1]?.getAttribute('aria-pressed')).toBe('true');
  });

  it('walks with Previous and Next, and a count picks its first step', async () => {
    await show();
    expect(heading().textContent).toBe('Step 6 of 6: Review');
    expect(screen.getByRole('button', { name: 'Next' }).getAttribute('aria-disabled')).toBe('true');
    fireEvent.click(screen.getByRole('button', { name: 'Previous' }));
    expect(heading().textContent).toBe('Step 5 of 6: Caller hung up');
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(heading().textContent).toBe('Step 6 of 6: Review');
    fireEvent.click(screen.getByRole('button', { name: /flag for a person/ }));
    expect(heading().textContent).toBe('Step 4 of 6: Flagged for a person');
    expect(document.activeElement).toBe(heading());
  });

  it('opens the evidence behind a line with its history, and closes it back to the line', async () => {
    await show();
    pickStep(2);
    const line = screen.getByRole('button', { name: /^Risk/ });
    line.focus();
    fireEvent.click(line);
    const dialog = await screen.findByRole('dialog', { name: 'Risk: Medium risk' });
    expect(within(dialog).getByText('First pass: ordinary.')).toBeTruthy();
    fireEvent.keyDown(dialog, { key: 'Escape' });
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
    expect(document.activeElement).toBe(line);
  });

  it('shows the reviewer summary as the gist after the call', async () => {
    await show();
    expect(screen.getByTestId(wallTestIds.storyGist).textContent).toMatch(/^The caller reported a lost card, got angry/);
  });

  it('shows the newest step sentence as the gist while live', async () => {
    await show({ ...angryDetail, state: 'live', ended_reason: null, ended_at: null });
    expect(screen.getByTestId(wallTestIds.storyGist).textContent).toBe('The call was flagged for a person to look at.');
    expect(steps()).toHaveLength(4);
  });

  it('says nothing was recorded when the reviewer left a list item as empty quotes', async () => {
    const review = { ...angryExplain.review, went_badly: ['""'], questions: [{ seq: null, about: '""' }] };
    setTransport(() => Promise.resolve(new Response(JSON.stringify({ ...angryExplain, review }), { headers: { 'content-type': 'application/json' } })));
    await show();
    const col = screen.getByRole('heading', { name: 'Went badly' }).parentElement;
    expect(col?.textContent).not.toContain('""');
    expect(col?.textContent).toContain('Nothing recorded.');
  });

  it('renders an older payload without signals or interventions', async () => {
    setTransport(() => Promise.resolve(new Response(exLoans, { headers: { 'content-type': 'application/json' } })));
    await show(JSON.parse(detLoans));
    expect(steps()).toHaveLength(6);
    expect(screen.getByRole('button', { name: /coach notes/ }).hasAttribute('disabled')).toBe(true);
  });

  it('stays quiet for a viewer who may not read the explanation', async () => {
    setFixtureUser('agent');
    renderWithProviders(<CallStory call={parseCallDetail(angryDetail)} turns={[]} />);
    expect(await screen.findByText(/call story is not available/)).toBeTruthy();
  });

  it('does not refetch the story on window focus, and says so when a poll fails', async () => {
    const calls = { explain: 0 };
    setTransport((input, init) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (!url.includes('/explain')) return fixtureTransport(input, init);
      calls.explain += 1;
      return calls.explain === 1 ? fixtureTransport(input, init) : Promise.resolve(new Response('{}', { status: 429, headers: { 'content-type': 'application/json' } }));
    });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await show({ ...angryDetail, state: 'live', ended_reason: null, ended_at: null });
      window.dispatchEvent(new Event('focus'));
      document.dispatchEvent(new Event('visibilitychange'));
      await vi.advanceTimersByTimeAsync(100);
      expect(calls.explain).toBe(1);
      expect(screen.queryByText(/not updating/)).toBeNull();
      await vi.advanceTimersByTimeAsync(6000);
      await waitFor(() => { expect(screen.getByText(/not updating/)).toBeTruthy(); });
    } finally { vi.useRealTimers(); }
  });
});
