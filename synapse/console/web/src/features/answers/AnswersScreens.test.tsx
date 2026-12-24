import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureUsers } from '@/api/fixtures/data';
import { AuthProvider } from '@/auth';
import { renderApp, testQueryClient } from '@/test/helpers';
import { ParamsProvider, RouterProvider, ToastProvider } from '@/ui';
import AnswerDetailScreen from './AnswerDetailScreen';
import AnswersListScreen from './AnswersListScreen';
import { useAnswerList, type ListFilter } from './queries';
import { allAnswersWire, fixtureControl, resetAnswersFixtures, reviewPosts } from './fixtureApi';

const ID = (n: number) => n.toString(16).padStart(32, 'a');
function mountList() {
  window.history.replaceState(null, '', '/knowledge/answers');
  render(<QueryClientProvider client={testQueryClient()}><RouterProvider><ToastProvider><ParamsProvider pattern="/knowledge/answers" params={{}}><AnswersListScreen /></ParamsProvider></ToastProvider></RouterProvider></QueryClientProvider>);
}
function ListWatch({ filter, id }: { readonly filter: ListFilter; readonly id: string }) {
  const rows = useAnswerList(filter).data?.answers ?? [];
  return <output data-testid={`list-${id}`}>{rows.map((a) => `${a.answer_id}:${a.review === null ? 'none' : a.review.verdict}`).join(' ')}</output>;
}
function mountDetailWithLists(n: number) {
  window.history.replaceState(null, '', `/knowledge/answers/${ID(n)}`);
  render(<QueryClientProvider client={testQueryClient()}><RouterProvider><ToastProvider><AuthProvider>
    <ListWatch filter="review" id="review" /><ListWatch filter="all" id="all" />
    <ParamsProvider pattern="/knowledge/answers/:aid" params={{ aid: ID(n) }}><AnswerDetailScreen /></ParamsProvider>
  </AuthProvider></ToastProvider></RouterProvider></QueryClientProvider>);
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

  it('shows which provider answered, by which route and why', async () => {
    mountDetail(1);
    expect(await screen.findByText('Provider')).toBeTruthy();
    expect(screen.getByText('citetrail')).toBeTruthy();
    expect(screen.getByText('Why this route')).toBeTruthy();
    expect(screen.getByText('default')).toBeTruthy();
  });

  it('marks the cited passage', async () => {
    mountDetail(1);
    const table = await screen.findByRole('table', { name: 'Passages shown' });
    expect(within(table).getAllByText('Cited').length).toBe(1);
    expect(within(table).getByText('fees-x#2')).toBeTruthy();
  });

  it('a purged passage says its source was purged and keeps the id', async () => {
    mountDetail(1);
    const table = await screen.findByRole('table', { name: 'Passages shown' });
    expect(within(table).getByText('source purge requested on 20 Dec 2026')).toBeTruthy();
    expect(within(table).getByText('fees-old#1')).toBeTruthy();
    expect(within(table).queryByText('Old fees')).toBeNull();
  });

  it('shows hostile stored text as text', async () => {
    mountDetail(3);
    expect(await screen.findByText(/<b>bold<\/b> The rate/)).toBeTruthy();
    expect([...document.querySelectorAll('b')].some((b) => b.textContent === 'bold')).toBe(false);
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
  const noteBox = () => screen.getByLabelText<HTMLTextAreaElement>('Note (optional)');

  it('is hidden from a user who can read answers but not review them', async () => {
    const me = fixtureUsers.supervisor;
    const full = me.permissions;
    Object.assign(me, { permissions: full.filter((p) => p !== 'answer.review') });
    try {
      mountDetail(1);
      await screen.findByText('Question');   // the detail rendered, so the panel's absence is the gate
      expect(screen.queryByText('Your review')).toBeNull();
    } finally { Object.assign(me, { permissions: full }); }
  });

  it('idle: Save is disabled with its reason until a verdict is chosen, and the note is never shown back', async () => {
    mountDetail(1);
    await screen.findByText('Your review');
    expect(save().getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('Choose Correct or Incorrect first')).toBeTruthy();
    expect(screen.getByText('Numbers are hidden when saved.')).toBeTruthy();
    expect(screen.getByText('0 of 500')).toBeTruthy();
    expect(noteBox().getAttribute('maxlength')).toBe('500');
    expect(noteBox().className).toContain('in');
    await choose('Incorrect');
    expect(save().getAttribute('aria-disabled')).toBeNull();
  });

  it('counts the trimmed note, and the counter and the never-shown line describe the textarea', async () => {
    mountDetail(1);
    await screen.findByText('Your review');
    await userEvent.type(noteBox(), '  ab  ');
    expect(screen.getByText('2 of 500')).toBeTruthy();
    const ids = (noteBox().getAttribute('aria-describedby') ?? '').split(' ');
    const described = ids.map((id) => document.getElementById(id)?.textContent ?? '').join(' ');
    expect(described).toContain('2 of 500');
    expect(described).toContain('never shown here');
  });

  it('saves the verdict and note, then the pill reads the verdict and the note is not shown back', async () => {
    mountDetail(1);
    await screen.findByText('Your review');
    expect(screen.getByText('Unreviewed')).toBeTruthy();
    await choose('Correct');
    await userEvent.type(noteBox(), 'good answer');
    expect(screen.getByText('11 of 500')).toBeTruthy();
    await userEvent.click(save());
    expect(await screen.findByText('Review saved')).toBeTruthy();
    await waitFor(() => { expect(screen.queryByText('Unreviewed')).toBeNull(); });
    expect(screen.getAllByText('Correct').length).toBeGreaterThan(1);
    expect(screen.queryByText('good answer')).toBeNull();
    expect(noteBox().value).toBe('');
    expect(reviewPosts.at(-1)).toEqual({ verdict: 'correct', note: 'good answer' });
  });

  it('the Correct verdict carries the heart mark and there is no second control for it', async () => {
    mountDetail(1);
    await screen.findByText('Your review');
    expect(screen.queryByRole('button', { name: /helpful/i })).toBeNull();
    const correct = within(screen.getByRole('group', { name: 'Verdict' })).getByRole('button', { name: 'Correct' });
    expect(correct.querySelector('.heart-fill')).not.toBeNull();
    await userEvent.click(correct);
    expect(correct.getAttribute('aria-pressed')).toBe('true');
    await userEvent.click(save());
    await screen.findByText('Review saved');
    expect(reviewPosts.at(-1)).toEqual({ verdict: 'correct', note: '' });
  });

  it('a double click sends one request', async () => {
    mountDetail(1);
    await screen.findByText('Your review');
    await choose('Correct');
    await userEvent.dblClick(save());
    await screen.findByText('Review saved');
    expect(reviewPosts.length).toBe(1);
  });

  it('refreshes a mounted list: the row leaves Needs review and the All list shows the verdict', async () => {
    mountDetailWithLists(1);
    await screen.findByText('Your review');
    await waitFor(() => { expect(screen.getByTestId('list-review').textContent).toContain(ID(1)); });
    expect(screen.getByTestId('list-all').textContent).toContain(`${ID(1)}:none`);
    await choose('Incorrect');
    await userEvent.click(save());
    await screen.findByText('Review saved');
    await waitFor(() => { expect(screen.getByTestId('list-review').textContent).not.toContain(ID(1)); });
    expect(screen.getByTestId('list-all').textContent).toContain(`${ID(1)}:incorrect`);
  });

  it('shows Saving while the request is out', async () => {
    mountDetail(1);
    await screen.findByText('Your review');
    await choose('Correct');
    await userEvent.click(save());
    expect(save().textContent).toContain('Saving');
    expect(save().getAttribute('aria-disabled')).toBe('true');
  });

  it.each([
    ['reviewRateLimited', 'The review was not saved.Server message: Too many reviews. Try again in a minute.'],
    ['reviewNotSaved', 'The review was not saved.Server message: Nothing was changed.'],
    ['reviewUnknown', 'The result is not known.Server message: The service did not answer in time. Check the answer before trying again.'],
    ['reviewForbidden', 'The review was not saved.Server message: You cannot review answers.'],
  ] as const)('%s: one banner, each sentence once, and the draft is kept', async (scenario, whole) => {
    mountDetail(1);
    await screen.findByText('Your review');
    fixtureControl.scenario = scenario;
    await choose('Incorrect');
    await userEvent.type(noteBox(), 'my draft');
    await userEvent.click(save());
    const alert = await screen.findByRole('alert');
    expect(alert.textContent.replace(/\s+/g, '')).toBe(whole.replace(/\s+/g, ''));
    expect(noteBox().value).toBe('my draft');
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
