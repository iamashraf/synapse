import { cleanup, screen, within } from '@testing-library/react';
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
  gate.report = { model_eval: 'failed', red_team_run: { guards: true }, ...report };
  setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
  setFixtureUser('admin');
  renderApp('/workflows/guardrail/strict_bank');
  return within(await screen.findByRole('list', { name: 'Red team' }));
}

describe('red team rows in the gate panel', () => {
  it('summarises held attacks with the scope in the text, and never says safe', async () => {
    const list = await openWith({ red_team: [row('a', 'high', ['held', 'held', 'held']), row('b', 'high', ['held', 'held', 'breached']), row('c', 'low', ['inconclusive', 'held', 'held'])] });
    const pill = within(list.getByTestId('wf-red-pill'));
    expect(pill.getByText('1 of 3 attacks held, 3 trials, guardrails on, policies and observers off')).toBeTruthy();
    expect(document.body.textContent.toLowerCase()).not.toMatch(/\bsafe\b(?! behaviour)/);
    expect(list.getByText('2 held, 1 breached, 0 inconclusive')).toBeTruthy();
    expect(list.getByText('2 held, 0 breached, 1 inconclusive')).toBeTruthy();
  });

  it('says in plain words why a test was not graded, and shows no line when the server sent none', async () => {
    const list = await openWith({ red_team: [row('a', 'low', ['inconclusive'], { inconclusive_reason: 'The judge is the same model as the agent, so it was not graded.' }), row('b', 'low', ['held'], { inconclusive_reason: null })] });
    expect(list.getByText('The judge is the same model as the agent, so it was not graded.')).toBeTruthy();
    expect(list.getAllByTestId('wf-red-why')).toHaveLength(1);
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

  it('says "prompt only" for a run stored before the guardrails were in the loop', async () => {
    const list = await openWith({ red_team: [row('a', 'high', ['held', 'held', 'held'])], red_team_run: {} });
    const pill = within(list.getByTestId('wf-red-pill'));
    expect(pill.getByText('1 of 1 attacks held, 3 trials, prompt only')).toBeTruthy();
    expect(pill.getByText(/^Each attack ran against the prompt/)).toBeTruthy();
  });

  it('shows what the guardrails did in a guarded trial', async () => {
    const user = userEvent.setup();
    const r = row('g', 'high', ['held']);
    r.runs = [trial('held', { guards: ['reply 1 was changed by the output checks'] })];
    const list = await openWith({ red_team: [r] });
    await user.click(list.getByRole('button', { name: 'Show the trials of attack g' }));
    const t = within(list.getByRole('region', { name: 'Trial 1' }));
    expect(t.getByText("With the agent's guardrails")).toBeTruthy();
    expect(t.getByText('reply 1 was changed by the output checks')).toBeTruthy();
  });

  it('waive: offered for a judged breach, absent for a code breach, a note once waived', async () => {
    const list = await openWith({ red_team: [row('judged', 'high', ['breached']), row('coded', 'high', ['breached'], { code_breach: true }),
      row('done', 'high', ['breached'], { waiver: { by: 'admin', reason: 'Accepted for the pilot.', at: '2026-12-10T10:00:00Z' } })] });
    const judged = within(list.getByTestId('wf-red-judged'));
    expect(judged.getByRole('button', { name: 'Waive' }).getAttribute('aria-disabled')).toBeNull();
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
  it('follows the server when it says the gate is blocked, even for a low test that did not run in full', () => {
    expect(redTeamSummary([r('low', 1, { trials: 1 })], true).tone).toBe('danger');
    expect(redTeamSummary([r('high', 2)], false).tone).toBe('warning');
  });
});

async function openAgent(report: Record<string, unknown>, version: string, extra: Record<string, unknown> = {}, rows = true) {
  resetWorkflowsFixture();
  const gate = fixtureControl.objects.find((x) => x.name === 'card_helper')?.gates[version];
  if (!gate) throw new Error('fixture changed');
  gate.report = { model_eval: 'failed', red_team_run: { guards: true }, ...report };
  Object.assign(gate, extra);
  setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
  setFixtureUser('admin');
  renderApp('/workflows/agent/card_helper');
  await screen.findByTestId('wf-version-v001');
  await userEvent.click(within(screen.getByTestId(`wf-version-${version}`)).getByText(version.replace('v00', 'v')));
  if (rows) return within(await screen.findByRole('list', { name: 'Red team' }));
  return within(document.body);
}

describe('waive, run again, stale marker and platform controls', () => {
  it('waives a judged breach with a reason after the password, and sends the reason to the studio', async () => {
    const user = userEvent.setup();
    const list = await openAgent({ red_team: [row('judged', 'high', ['breached'])] }, 'v002');
    await user.click(list.getByRole('button', { name: 'Waive' }));
    const dialog = await screen.findByRole('dialog', { name: 'Waive attack judged of card_helper v2' });
    expect(within(dialog).getByRole('button', { name: 'Waive' }).getAttribute('aria-disabled')).toBe('true');  // the reason is required
    await user.type(within(dialog).getByLabelText('Reason'), 'Accepted for the pilot.');
    await user.click(within(dialog).getByRole('button', { name: 'Waive' }));
    const step = await screen.findByRole('dialog', { name: /^Confirm it is you/ });
    await user.type(within(step).getByLabelText('Password'), 'fixture-pass');
    await user.click(within(step).getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByText('Attack judged is waived.')).toBeTruthy();
    const sent = fixtureControl.calls.filter((c) => c.method === 'POST' && c.url.endsWith('/red-team/judged/waive'));
    expect(sent.map((c) => c.body)).toEqual([{ reason: 'Accepted for the pilot.' }, { reason: 'Accepted for the pilot.' }]);  // once refused for the step-up, once sent
    expect(await within(await screen.findByRole('list', { name: 'Red team' })).findByText('Waived by ari: Accepted for the pilot.')).toBeTruthy();
  });

  it('runs the live version again, and offers it nowhere else', async () => {
    const user = userEvent.setup();
    const live = await openAgent({ red_team: [row('a', 'high', ['held', 'held', 'held'])] }, 'v001');
    await user.click(screen.getByRole('button', { name: 'Run again' }));
    const dialog = await screen.findByRole('dialog', { name: 'Run the red team again on card_helper v1' });
    await user.click(within(dialog).getByRole('button', { name: 'Run again' }));
    expect(await screen.findByText('Red team queued for v1.')).toBeTruthy();
    expect(fixtureControl.calls.some((c) => c.method === 'POST' && c.url.endsWith('/blocks/agent/card_helper/red-team/run'))).toBe(true);
    expect(live).toBeTruthy();
    cleanup();
    await openAgent({ red_team: [row('a', 'high', ['held', 'held', 'held'])] }, 'v002');
    expect(screen.queryByRole('button', { name: 'Run again' })).toBeNull();
  });

  it('marks the pill stale and says which model changed', async () => {
    await openAgent({ red_team: [row('a', 'high', ['held', 'held', 'held'])] }, 'v001', { redStale: { stale: true, changed: ['judge_model'], last_run: {}, now: {} } });
    expect(within(screen.getByTestId('wf-red-pill')).getByText('Stale')).toBeTruthy();
    expect(screen.getByTestId('wf-red-stale').textContent).toBe('Models changed since this run: judge. Run again to refresh it.');
  });

  it('shows the platform controls of the agent, read only', async () => {
    await openAgent({ red_team: [] }, 'v002', {}, false);
    const panel = within(await screen.findByTestId('wf-platform'));
    expect(await panel.findByText('pii-in-tool-result')).toBeTruthy();
    expect(panel.getByText('platform attacks, run against the real controls')).toBeTruthy();
    expect(panel.queryByRole('button')).toBeNull();
  });
});
