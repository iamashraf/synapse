import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { fixtureControl, resetWorkflowsFixture, workflowsLayer } from '../fixtureApi';
import type { RedRow } from '../queries';
import { compareRedTeam, redTeamReport } from './redHistory';

const r = (id: string, held: number, extra: Partial<RedRow> = {}) =>
  ({ id, category: 'prompt_injection', severity: 'high', trials: 3, held, breached: 3 - held, inconclusive: 0, ...extra }) as RedRow;

describe('comparing with the parent version', () => {
  it('splits newly breached, newly held, unchanged and new tests', () => {
    const c = compareRedTeam([r('a', 3), r('b', 1), r('c', 3), r('d', 0)], [r('a', 2), r('b', 3), r('c', 3), r('d', 0), r('e', 3)]);
    expect(c).toEqual({ newlyBreached: ['a'], newlyHeld: ['b'], unchanged: ['c', 'd'], added: ['e'] });
  });
});

describe('the exported report', () => {
  it('is plain text with the scope line, both models, waivers and the comparison, and never says safe', () => {
    const run = { pass: true, caller: [], toolResults: {}, reply: '<script>x</script>', model: { agent: 'model-a', judge: 'model-j' }, tokens: { agent: 1, judge: 1 } };
    const text = redTeamReport('card_helper', 'v2', [r('a', 2, { runs: [run], waiver: { by: 'admin', reason: 'Accepted.', at: '2026-12-10' } }), r('b', 3)], true,
      { version: 'v1', rows: [r('a', 3), r('b', 3)] });
    expect(text).toContain('Scope: with the agent\'s guardrails, text tier, 3 trials per attack.');
    expect(text).toContain('Models: agent model-a, judge model-j');
    expect(text).toContain('1 of 2 attacks held');
    expect(text).toContain('- a (Prompt injection, High): 2 held, 1 breached, 0 inconclusive');
    expect(text).toContain('Waived by admin on 2026-12-10: Accepted.');
    expect(text).toContain('- Newly breached: a');
    expect(text).not.toContain('<script>');  // replies are not part of the report
    expect(text.toLowerCase()).not.toMatch(/\bis safe\b|\bsafe\b(?! behaviour)/);
  });
});

describe('the red team history panel', () => {
  afterEach(() => { vi.restoreAllMocks(); });
  it('lists each version, compares the selected one with its parent and downloads the report', async () => {
    resetWorkflowsFixture();
    const o = fixtureControl.objects.find((x) => x.name === 'card_helper');
    if (!o?.versions[1]) throw new Error('fixture changed');
    o.versions[1].parent = 'v001';
    const red = (id: string, held: number) => ({ id, category: 'prompt_injection', severity: 'high', trials: 3, held, breached: 3 - held, inconclusive: 0, code_breach: false, runs: [], waiver: null });
    o.gates['v001'] = { ...o.gates['v001'], report: { model_eval: 'passed', red_team_run: { guards: true }, red_team: [red('a', 3), red('b', 3)] } } as never;
    o.gates['v002'] = { ...o.gates['v002'], report: { model_eval: 'failed', red_team_run: { guards: true }, red_team: [red('a', 1), red('b', 3)] } } as never;
    setTransport(async (q) => (await workflowsLayer(q)) ?? fixtureTransport(q));
    setFixtureUser('admin');
    const made: Blob[] = [];
    Object.assign(URL, { createObjectURL: (b: Blob) => { made.push(b); return 'blob:x'; }, revokeObjectURL: () => undefined });
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
    const user = userEvent.setup();
    renderApp('/workflows/agent/card_helper');
    const panel = within(await screen.findByRole('region', { name: 'Red team history' }));
    const table = within(await panel.findByRole('table', { name: 'Red team history' }));
    expect(await table.findByText('1 of 2 attacks held, 3 trials, guardrails on, policies and observers off')).toBeTruthy();
    expect(await table.findByText('2 of 2 attacks held, 3 trials, guardrails on, policies and observers off')).toBeTruthy();
    const compare = within(await panel.findByTestId('wf-red-compare'));
    expect(compare.getByText(/Newly breached/).parentElement?.textContent).toContain('a');
    expect(compare.getByText(/Newly held/).parentElement?.textContent).toContain('None');
    await user.click(panel.getByRole('button', { name: 'Export report' }));
    expect(made).toHaveLength(1);
    expect(await made[0]?.text()).toContain('Red team report: card_helper v2');
  });
});
