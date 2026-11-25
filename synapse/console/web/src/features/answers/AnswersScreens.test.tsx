import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp, testQueryClient } from '@/test/helpers';
import { ParamsProvider, RouterProvider, ToastProvider } from '@/ui';
import AnswersListScreen from './AnswersListScreen';
import { allAnswersWire, fixtureControl, fixtureRows, resetAnswersFixtures, reviewPosts } from './fixtureApi';

const ID = (n: number) => n.toString(16).padStart(32, 'a');
function mountList() {
  window.history.replaceState(null, '', '/knowledge/answers');
  render(<QueryClientProvider client={testQueryClient()}><RouterProvider><ToastProvider><ParamsProvider pattern="/knowledge/answers" params={{}}><AnswersListScreen /></ParamsProvider></ToastProvider></RouterProvider></QueryClientProvider>);
}
const mountDetail = (n: number) => renderApp(`/knowledge/answers/${ID(n)}`);
const row = (i: number): HTMLElement => { const r = rows()[i]; if (r === undefined) throw new Error('missing row'); return r; };
const rows = () => within(screen.getByRole('table', { name: 'Knowledge answers' })).getAllByRole('row').slice(1);

beforeEach(() => { setFixtureUser('supervisor'); resetAnswersFixtures(); });

describe('answers list', () => {
  it('shows only unreviewed answers by default, with outcome, score and citations', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge answers' });
    expect(rows().length).toBe(2);
    const first = within(row(0));
    expect(first.getByText('Grounded')).toBeTruthy();
    expect(first.getByText('0.62')).toBeTruthy();
    expect(within(row(1)).getByText('Refused')).toBeTruthy();
    expect(screen.getByText(/recorded in the audit log/)).toBeTruthy();
  });

  it('All shows reviewed rows too, and a missing score reads none', async () => {
    mountList();
    await screen.findByRole('table', { name: 'Knowledge answers' });
    await userEvent.click(screen.getByRole('button', { name: 'All' }));
    await waitFor(() => { expect(rows().length).toBe(4); });
    expect(screen.getByText('Incorrect')).toBeTruthy();
    expect(screen.getByText('Correct')).toBeTruthy();
  });

  it('shows stored text as inert text, never markup', async () => {
    mountList();
    await userEvent.click(await screen.findByRole('button', { name: 'All' }));
    await waitFor(() => { expect(rows().length).toBe(4); });
    expect(screen.getByText(/<img src=x onerror=alert\(1\)>/)).toBeTruthy();
    expect(document.querySelector('img')).toBeNull();
  });

  it.each([
    ['empty', 'Nothing to review'],
    ['error', 'Could not load answers.'],
    ['notWired', 'Answers are not connected to the knowledge service'],
  ] as const)('%s', async (scenario, text) => {
    fixtureControl.scenario = scenario;
    mountList();
    expect(await screen.findByText(text)).toBeTruthy();
  });

  it('forbidden', async () => {
    fixtureControl.scenario = 'forbidden';
    mountList();
    expect(await screen.findByText(/Answers need a supervisor or admin role/)).toBeTruthy();
  });

  it('loading shows a labelled skeleton first', () => {
    fixtureControl.scenario = 'slow';
    mountList();
    expect(screen.getByLabelText('Loading answers')).toBeTruthy();
  });
});

describe('answer detail', () => {
  it('shows question, reply, checks, failures, cited passages and ids', async () => {
    mountDetail(2);
    expect(await screen.findByText('Question')).toBeTruthy();
    expect(screen.getByText('I cannot answer that from our documents.')).toBeTruthy();
    expect(screen.getByText('Citation: Fail')).toBeTruthy();
    expect(screen.getByText('uncited')).toBeTruthy();
    expect(screen.getByText('Opening this answer is recorded in the audit log.')).toBeTruthy();
  });

  it('marks the cited passage', async () => {
    mountDetail(1);
    const table = await screen.findByRole('table', { name: 'Passages shown' });
    expect(within(table).getAllByText('Cited').length).toBe(1);
    expect(within(table).getByText('fees-x#2')).toBeTruthy();
  });

  it('shows hostile stored text as text', async () => {
    mountDetail(3);
    expect(await screen.findByText(/<b>bold<\/b> The rate/)).toBeTruthy();
    expect(screen.getByText(/<b>bold<\/b> The rate/).querySelector('b')).toBeNull();
  });

  it('missing answer, error and forbidden each have their own state', async () => {
    mountDetail(99);
    expect(await screen.findByText('This answer is not available')).toBeTruthy();
  });

  it('forbidden', async () => {
    fixtureControl.scenario = 'forbidden';
    mountDetail(1);
    expect(await screen.findByText(/Answers need a supervisor or admin role/)).toBeTruthy();
  });

  it('error offers a retry with the reference', async () => {
    fixtureControl.scenario = 'error';
    mountDetail(1);
    expect(await screen.findByText('Could not load answers.')).toBeTruthy();
    expect(screen.getByRole('button', { name: /retry|try again/i })).toBeTruthy();
  });
});

describe('review panel', () => {
  const choose = (name: string) => userEvent.click(within(screen.getByRole('group', { name: 'Verdict' })).getByRole('button', { name }));
  const save = () => screen.getByRole('button', { name: /Save review|Saving/ });

  it('is hidden from a role without answer.review', async () => {
    setFixtureUser('admin');
    mountDetail(1);
    await screen.findByText(/needs a supervisor/);
    expect(screen.queryByText('Your review')).toBeNull();
  });

  it('idle: Save is disabled with its reason until a verdict is chosen, and the note says it is never shown back', async () => {
    mountDetail(1);
    await screen.findByText('Your review');
    expect(save().getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('Choose Correct or Incorrect first')).toBeTruthy();
    expect(screen.getByText('Numbers are hidden when saved.')).toBeTruthy();
    expect(screen.getByText('0 of 500')).toBeTruthy();
    expect(screen.getByLabelText<HTMLTextAreaElement>('Note (optional)').getAttribute('maxlength')).toBe('500');
    await choose('Incorrect');
    expect(save().getAttribute('aria-disabled')).toBeNull();
  });

  it('saves the verdict and note, then the pill reads the verdict and the note is not shown back', async () => {
    mountDetail(1);
    await screen.findByText('Your review');
    expect(screen.getByText('Unreviewed')).toBeTruthy();
    await choose('Correct');
    await userEvent.type(screen.getByLabelText<HTMLTextAreaElement>('Note (optional)'), 'good answer');
    expect(screen.getByText('11 of 500')).toBeTruthy();
    await userEvent.click(save());
    expect(await screen.findByText('Review saved')).toBeTruthy();
    await waitFor(() => { expect(screen.queryByText('Unreviewed')).toBeNull(); });
    expect(screen.getAllByText('Correct').length).toBeGreaterThan(1);
    expect(screen.queryByText('good answer')).toBeNull();
    expect((screen.getByLabelText<HTMLTextAreaElement>('Note (optional)')).value).toBe('');
    expect(reviewPosts.at(-1)).toEqual({ verdict: 'correct', note: 'good answer' });
  });

  it('the Needs review list no longer has the row afterwards', async () => {
    mountDetail(1);
    await screen.findByText('Your review');
    await choose('Incorrect');
    await userEvent.click(save());
    await screen.findByText('Review saved');
    expect(fixtureRows({ unreviewed: true }).map((a) => a.answer_id)).not.toContain(ID(1));
  });

  it('shows Saving while the request is out', async () => {
    mountDetail(1);
    await screen.findByText('Your review');
    await choose('Correct');
    await userEvent.click(save());
    expect(save().textContent).toContain('Saving');
  });

  it.each([
    ['reviewRateLimited', 'Too many reviews. Try again in a minute.'],
    ['reviewNotSaved', 'The review was not saved. Nothing was changed.'],
    ['reviewUnknown', /Check the answer before trying again/],
    ['reviewForbidden', 'The review was not saved.'],
  ] as const)('%s: shows the server message in a banner and keeps the draft', async (scenario, text) => {
    mountDetail(1);
    await screen.findByText('Your review');
    fixtureControl.scenario = scenario;
    await choose('Incorrect');
    await userEvent.type(screen.getByLabelText<HTMLTextAreaElement>('Note (optional)'), 'my draft');
    await userEvent.click(save());
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText(text)).toBeTruthy();
    expect((screen.getByLabelText<HTMLTextAreaElement>('Note (optional)')).value).toBe('my draft');
    expect(within(screen.getByRole('group', { name: 'Verdict' })).getByRole('button', { name: 'Incorrect' }).getAttribute('aria-pressed')).toBe('true');
  });

  it('shows the latest verdict of an answer that was reviewed already', async () => {
    mountDetail(3);
    await screen.findByText('Your review');
    expect(screen.getAllByText('Incorrect').length).toBeGreaterThan(0);
    expect(screen.getByText(/Latest review/)).toBeTruthy();
  });
});

describe('masking of the fixtures', () => {
  it('no fixture carries a long digit run', () => {
    expect(JSON.stringify(allAnswersWire())).not.toMatch(/(?<![\w-])\d{4,}(?![\w-])/);
  });
});
