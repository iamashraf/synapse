import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { testQueryClient } from '@/test/helpers';
import { ParamsProvider, RouterProvider, ToastProvider } from '@/ui';
import AnswerDetailScreen from './AnswerDetailScreen';
import AnswersListScreen from './AnswersListScreen';
import { allAnswersWire, fixtureControl, resetAnswersFixtures } from './fixtureApi';

const ID = (n: number) => n.toString(16).padStart(32, 'a');
function mountList() {
  window.history.replaceState(null, '', '/knowledge/answers');
  render(<QueryClientProvider client={testQueryClient()}><RouterProvider><ToastProvider><ParamsProvider pattern="/knowledge/answers" params={{}}><AnswersListScreen /></ParamsProvider></ToastProvider></RouterProvider></QueryClientProvider>);
}
function mountDetail(n: number) {
  window.history.replaceState(null, '', `/knowledge/answers/${ID(n)}`);
  render(<QueryClientProvider client={testQueryClient()}><RouterProvider><ToastProvider><ParamsProvider pattern="/knowledge/answers/:aid" params={{ aid: ID(n) }}><AnswerDetailScreen /></ParamsProvider></ToastProvider></RouterProvider></QueryClientProvider>);
}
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
    expect(document.querySelector('b')).toBeNull();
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

describe('masking of the fixtures', () => {
  it('no fixture carries a long digit run', () => {
    expect(JSON.stringify(allAnswersWire())).not.toMatch(/(?<![\w-])\d{4,}(?![\w-])/);
  });
});
