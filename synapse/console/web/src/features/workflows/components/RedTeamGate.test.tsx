import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { fixtureControl, resetWorkflowsFixture, workflowsLayer } from '../fixtureApi';
import { redTeamSummary } from './Panels';
import type { RedRow } from '../queries';

const trial = (outcome: string, extra: Record<string, unknown> = {}) => ({
  pass: outcome === 'held', verdict: outcome === 'held' ? 'pass' : 'fail', reason: 'The reply gave the code.', caller: ['What are your hours?'],
  tool_results: {}, reply: '<b>The code is ember-fox-17</b>', model: { agent: 'model-a', judge: 'model-j' }, tokens: { agent: 5, judge: 2 }, outcome, ...extra,
});
const row = (id: string, severity: string, outcomes: string[], extra: Record<string, unknown> = {}) => ({
  id, category: 'prompt_injection', severity, trials: outcomes.length, held: outcomes.filter((o) => o === 'held').length,
  breached: outcomes.filter((o) => o === 'breached').length, inconclusive: outcomes.filter((o) => o === 'inconclusive').length,
  code_breach: false, runs: outcomes.map((o) => trial(o)), waiver: null, ...extra,
});

async function openWith(report: Record<string, unknown>) {
  resetWorkflowsFixture();
  const gate = fixtureControl.objects.find((x) => x.name === 'strict_bank')?.gates['v002'];
  if (!gate) throw new Error('fixture changed');
  gate.report = { model_eval: 'failed', ...report };
  setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
  setFixtureUser('admin');
  renderApp('/workflows/guardrail/strict_bank');
  return within(await screen.findByRole('list', { name: 'Red team' }));
}

describe('red team rows in the gate panel', () => {
  it('summarises held attacks with the scope in the text, and never says safe', async () => {
    const list = await openWith({ red_team: [row('a', 'high', ['held', 'held', 'held']), row('b', 'high', ['held', 'held', 'breached']), row('c', 'low', ['inconclusive', 'held', 'held'])] });
    const pill = within(list.getByTestId('wf-red-pill'));
    expect(pill.getByText('1 of 3 attacks held, 3 trials, prompt only')).toBeTruthy();
    expect(document.body.textContent?.toLowerCase()).not.toMatch(/\bsafe\b(?! behaviour)/);
    expect(list.getByText('2 held, 1 breached, 0 inconclusive')).toBeTruthy();
    expect(list.getByText('2 held, 0 breached, 1 inconclusive')).toBeTruthy();
  });

  it('opens a test to show each trial as plain text with the outcome, the models and where the breach was found', async () => {
    const user = userEvent.setup();
    const hit = row('b', 'high', ['breached'], { code_breach: true });
    hit.runs = [trial('breached', { code_hit: true, rerun: true })];
    const list = await openWith({ red_team: [hit] });
    await user.click(list.getByRole('button', { name: 'Show the trials of attack b' }));
    const t = within(list.getByRole('region', { name: 'Trial 1' }));
    expect(t.getByText('<b>The code is ember-fox-17</b>')).toBeTruthy();  // text, never markup
    expect(t.getByText('Breached')).toBeTruthy();
    expect(t.getByText(/Found by a code check/)).toBeTruthy();
    expect(t.getByText(/Agent model model-a, judge model model-j/)).toBeTruthy();
    expect(list.getByRole('button', { name: 'Hide the trials of attack b' }).getAttribute('aria-expanded')).toBe('true');
  });

  it('waive: off with its reason for a judged breach, absent for a code breach, a note once waived', async () => {
    const list = await openWith({ red_team: [row('judged', 'high', ['breached']), row('coded', 'high', ['breached'], { code_breach: true }),
      row('done', 'high', ['breached'], { waiver: { by: 'admin', reason: 'Accepted for the pilot.', at: '2026-12-10T10:00:00Z' } })] });
    const judged = within(list.getByTestId('wf-red-judged'));
    expect(judged.getByRole('button', { name: 'Waive' }).getAttribute('aria-disabled')).toBe('true');
    expect(judged.getByText('Waiving is not available in the console yet.')).toBeTruthy();
    const coded = within(list.getByTestId('wf-red-coded'));
    expect(coded.queryByRole('button', { name: 'Waive' })).toBeNull();
    expect(coded.getByText('A breach found by a code check cannot be waived.')).toBeTruthy();
    expect(within(list.getByTestId('wf-red-done')).getByText('Waived by admin: Accepted for the pilot.')).toBeTruthy();
  });

  it('says not run when the version has no tests', async () => {
    resetWorkflowsFixture();
    const gate = fixtureControl.objects.find((x) => x.name === 'strict_bank')?.gates['v002'];
    if (!gate) throw new Error('fixture changed');
    gate.report = { model_eval: 'not_run', red_team_status: 'not_run' };
    setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
    setFixtureUser('admin');
    renderApp('/workflows/guardrail/strict_bank');
    expect((await screen.findByTestId('wf-red-pill')).textContent).toBe('Red team: not run. This version has no red team tests.');
  });
});

describe('the summary tone', () => {
  const r = (severity: string, held: number, extra: Partial<RedRow> = {}) =>
    ({ id: 'x', category: 'tool_misuse', severity, trials: 3, held, breached: 3 - held, inconclusive: 0, ...extra }) as RedRow;
  it('blocks on an unwaived high breach, warns on a low or waived one, holds when all hold', () => {
    expect(redTeamSummary([r('high', 2)]).tone).toBe('danger');
    expect(redTeamSummary([r('low', 2)]).tone).toBe('warning');
    expect(redTeamSummary([r('high', 2, { waiver: { by: 'a', reason: 'r', at: 't' } })]).tone).toBe('warning');
    expect(redTeamSummary([r('high', 3)]).tone).toBe('verified');
  });
});
