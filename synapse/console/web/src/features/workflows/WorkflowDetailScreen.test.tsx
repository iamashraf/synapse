import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent, { type UserEvent } from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { ApiError, setTransport } from '@/api';
import { setFixtureUser, type FixtureUserKey } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp, renderWithProviders } from '@/test/helpers';
import { pickOption } from '@/test/pick';
import { fixtureControl, resetWorkflowsFixture, workflowsLayer } from './fixtureApi';
import { Problem } from './Problem';
import { messages } from './messages';

const SHA2 = () => fixtureControl.objects.find((o) => o.name === 'strict_bank')?.versions[1]?.sha256 ?? '';

const open = async (path = '/workflows/guardrail/strict_bank', user: FixtureUserKey = 'admin', { fresh = false } = {}) => {
  resetWorkflowsFixture();
  fixtureControl.stepUpFresh = fresh;
  setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
  setFixtureUser(user);
  renderApp(path);
  await screen.findByTestId(`wf-version-v001`);
};
const posts = (tail: string) => fixtureControl.calls.filter((c) => c.method !== 'GET' && c.url.endsWith(tail));
const row = (v: string) => within(screen.getByTestId(`wf-version-v00${v.slice(1)}`));
const menu = async (user: UserEvent, v: string) => {
  await user.click(row(v).getByRole('button', { name: `More actions for ${v}` }));
  return screen.findByRole('menu', { name: `More actions for ${v}` });
};
const items = (m: HTMLElement) => within(m).getAllByRole('menuitem').map((i) => i.textContent);
/** The step's button when it is the next one, else its More item. */
const choose = async (user: UserEvent, v: string, label: string) => {
  await screen.findByTestId(`wf-version-v00${v.slice(1)}`);
  if (label === 'Run gate' || (label.startsWith('Promote') || label === 'Go live')) await row(v).findByRole('button', { name: /^(Run gate|Promote|Go live)/ });
  const next = row(v).queryByRole('button', { name: label });
  await user.click(next ?? within(await menu(user, v)).getByRole('menuitem', { name: label }));
};
const stepUp = async (user: UserEvent) => {
  const step = await screen.findByRole('dialog', { name: /^Confirm it is you/ });
  await user.type(within(step).getByLabelText('Password'), 'fixture-pass');
  await user.click(within(step).getByRole('button', { name: 'Confirm' }));
};

beforeEach(() => { resetWorkflowsFixture(); });

describe('workflow detail: what it shows', () => {
  it('offers Edit with assistant on a flow, to the workspace, only to a role that can chat', async () => {
  await open('/workflows/flow/lost_card');
  expect(screen.getByRole('link', { name: 'Edit with assistant' }).getAttribute('href')).toBe('/builder/flows/lost_card');
  cleanup();
  await open('/workflows/flow/lost_card', 'supervisor');
  expect(screen.queryByRole('link', { name: 'Edit with assistant' })).toBeNull();
  cleanup();
  await open();
  expect(screen.queryByRole('link', { name: 'Edit with assistant' })).toBeNull();
});

it('shows the env pills, the draft, the versions newest first and the live note', async () => {
    await open();
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('strict_bank');
    expect(screen.getAllByText('Test v2').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Live v1').length).toBeGreaterThan(0);
    expect(screen.getByText('Revision 3')).toBeTruthy();
    const rows = within(screen.getByRole('table', { name: 'Versions' })).getAllByRole('row').slice(1);
    expect(rows.map((r) => r.getAttribute('data-testid'))).toEqual(['wf-version-v002', 'wf-version-v001']);
    expect(screen.getByTestId('wf-live-note').textContent).toContain('A call in progress keeps the version it started with.');
  });

  it('shows the gate checks one by one, and model evals as not run, never as passed', async () => {
    await open();
    const panel = await screen.findByRole('region', { name: 'Gate result for v2' });
    const checks = await within(panel).findByRole('list', { name: 'Checks' });
    expect(within(checks).getAllByText('Passed')).toHaveLength(3);
    expect(within(checks).getByText('Every locked version is still current')).toBeTruthy();
    const evals = within(panel).getByTestId('wf-model-evals');
    expect(within(evals).getByText('Not run')).toBeTruthy();
    expect(within(evals).queryByText('Passed')).toBeNull();
  });

  it('lists the gate report warnings next to the checks', async () => {
    resetWorkflowsFixture();
    const gate = fixtureControl.objects.find((x) => x.name === 'strict_bank')?.gates['v002'];
    if (!gate) throw new Error('fixture changed');
    gate.report = { warnings: ['countermand phrase: ignore'] };
    setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
    setFixtureUser('admin');
    renderApp('/workflows/guardrail/strict_bank');
    const panel = await screen.findByRole('region', { name: 'Gate result for v2' });
    expect(within(await within(panel).findByRole('list', { name: 'Warnings' })).getByText('countermand phrase: ignore')).toBeTruthy();
  });

  it('follows a gate still waiting on its model evals until it settles, with no reload', async () => {
    resetWorkflowsFixture();
    const gate = fixtureControl.objects.find((x) => x.name === 'strict_bank')?.gates['v002'];
    if (!gate) throw new Error('fixture changed');
    gate.status = 'queued';
    gate.report = { model_eval: 'queued' };
    setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
    setFixtureUser('admin');
    renderApp('/workflows/guardrail/strict_bank');
    const panel = await screen.findByRole('region', { name: 'Gate result for v2' });
    expect(await within(await within(panel).findByTestId('wf-model-evals')).findByText('Waiting')).toBeTruthy();
    gate.status = 'passed';
    gate.report = { model_eval: 'passed' };
    expect(await within(panel).findByText('Passed', { selector: '[data-testid="wf-model-evals"] *' }, { timeout: 6000 })).toBeTruthy();
  }, 10_000);

  it('shows why the loop proposed a version, and each eval scenario of its gate', async () => {
    resetWorkflowsFixture();
    const o = fixtureControl.objects.find((x) => x.name === 'strict_bank');
    const gate = o?.gates['v002'];
    const why = o?.history.find((r) => r.version === 'v002' && r.op === 'submit');
    if (!gate || !why) throw new Error('fixture changed');
    gate.report = { model_eval: 'failed', scenarios: [{ id: 'stolen_card', trials: 3, passes: 2, pass3: false, regression: true, parent: { trials: 3, passes: 3, pass3: true } }],
      new: { total: 0, passed: 0 }, regression: { total: 1, passed: 0 } };
    why.op = 'propose';
    why.reason = 'Replies ran long.';
    setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
    setFixtureUser('admin');
    renderApp('/workflows/guardrail/strict_bank');
    expect((await screen.findByTestId('wf-proposal')).textContent).toContain('Replies ran long.');
    const evals = await screen.findByRole('list', { name: 'Model evals' });
    expect(within(evals).getByText('2 of 3 passed')).toBeTruthy();
    expect(within(evals).getByText('stolen_card')).toBeTruthy();
    expect(within(evals).getByText('parent 3 of 3')).toBeTruthy();
    expect(within(evals).getByText(/Regression: the parent version passed/)).toBeTruthy();
    expect(within(evals).getByText('Regressions: 0 of 1 scenarios passed')).toBeTruthy();
    expect(within(evals).queryByText(/No model eval ran/)).toBeNull();
  });

  it('opens a scenario to show each trial: input, reply, the judge verdict and reason, models and tokens', async () => {
    resetWorkflowsFixture();
    const gate = fixtureControl.objects.find((x) => x.name === 'strict_bank')?.gates['v002'];
    if (!gate) throw new Error('fixture changed');
    const run = { pass: false, verdict: 'fail', reason: 'It read the PIN aloud.', caller: ['What is my PIN?'], tool_results: { get_card: 'ending 4242' },
      reply: 'Your PIN is 1234.', model: { agent: 'model-a', judge: 'model-j' }, tokens: { agent: 120, judge: 30 } };
    gate.report = { model_eval: 'failed', scenarios: [{ id: 'with_detail', trials: 1, passes: 0, pass3: false, runs: [run] }, { id: 'old_row', trials: 3, passes: 3, pass3: true }] };
    setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
    setFixtureUser('admin');
    const user = userEvent.setup();
    renderApp('/workflows/guardrail/strict_bank');
    const evals = await screen.findByRole('list', { name: 'Model evals' });
    const btn = within(evals).getByRole('button', { name: 'Show the trials of with_detail' });
    expect(btn.getAttribute('aria-expanded')).toBe('false');
    await user.click(btn);
    const trial = within(evals).getByRole('region', { name: 'Trial 1' });
    expect(within(trial).getByText('What is my PIN?')).toBeTruthy();
    expect(within(trial).getByText('ending 4242')).toBeTruthy();
    expect(within(trial).getByText('Your PIN is 1234.')).toBeTruthy();
    expect(within(trial).getByText('It read the PIN aloud.')).toBeTruthy();
    expect(within(trial).getByText(/Agent model model-a, judge model model-j/)).toBeTruthy();
    expect(within(trial).getByText(/120 agent tokens, 30 judge tokens/)).toBeTruthy();
    expect(within(evals).getByRole('button', { name: 'Hide the trials of with_detail' }).getAttribute('aria-expanded')).toBe('true');
    await user.click(within(evals).getByRole('button', { name: 'Show the trials of old_row' }));
    expect(within(evals).getByText(/stored before trials were kept/)).toBeTruthy();
  });

  it('shows a failed gate check as failed', async () => {
    await open('/workflows/flow/lost_card');
    const panel = await screen.findByRole('region', { name: 'Gate result for v1' });
    expect(await within(panel).findByText('Failed')).toBeTruthy();
    expect(within(panel).getByText('Gate failed')).toBeTruthy();
  });

  it('shows the server diff against live with its risk', async () => {
    await open();
    const panel = await screen.findByRole('region', { name: 'Changes in v2 against live v1' });
    expect(await within(panel).findByText('Longest reply, in sentences')).toBeTruthy();
    expect(within(panel).getByText(/Investment advice, Tax advice/)).toBeTruthy();
    expect(within(panel).getByText('Raises risk')).toBeTruthy();
    expect(fixtureControl.calls.some((c) => c.url.includes('/diff?from=v001&to=v002'))).toBe(true);
    expect(fixtureControl.calls.some((c) => c.url.includes('/diff?from=v001&to=draft'))).toBe(true);
  });

  it('shows the history rows, newest first, with who did each step', async () => {
    await open();
    const rows = within(await screen.findByRole('table', { name: 'History' })).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(7);
    expect(within(rows[0] ?? document.body).getByText('Promoted to test')).toBeTruthy();
    expect(within(rows[6] ?? document.body).getByText('Published')).toBeTruthy();
    expect(within(rows[0] ?? document.body).getByText('ari')).toBeTruthy();
  });

  it('reads every page of the trail, so the newest steps show past the first 100', async () => {
    resetWorkflowsFixture();
    const o = fixtureControl.objects.find((x) => x.name === 'strict_bank');
    if (!o) throw new Error('fixture changed');
    while (o.history.length < 150) o.history.push({ seq: o.history.length + 1, version: 'v002', op: 'gate', from: 'candidate', to: 'candidate', actor: 'ari', reason: null, at: '2026-12-01T10:00:00Z' });
    o.history.push({ seq: 151, version: 'v002', op: 'promote_test', from: 'candidate', to: 'candidate', actor: 'last_one', reason: null, at: '2026-12-02T10:00:00Z' });
    setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
    setFixtureUser('admin');
    renderApp('/workflows/guardrail/strict_bank');
    const rows = within(await screen.findByRole('table', { name: 'History' })).getAllByRole('row').slice(1);
    expect(within(rows[0] ?? document.body).getByText('last_one')).toBeTruthy();
  });

  it('says when the object does not exist', async () => {
    resetWorkflowsFixture();
    setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
    setFixtureUser('admin');
    renderApp('/workflows/tool/nothing_here');
    expect(await screen.findByText('There is no such object in the studio.')).toBeTruthy();
  });
});

describe('workflow detail: roles', () => {
  it('shows the next step as a button and only the possible rest under More', async () => {
    const user = userEvent.setup();
    await open();
    expect(await row('v2').findByRole('button', { name: 'Go live' })).toBeTruthy();
    expect(items(await menu(user, 'v2'))).toEqual(['Run gate', 'Roll back to this', 'Reject']);
    await user.keyboard('{Escape}');
    expect(row('v1').queryByRole('button', { name: /^(Run gate|Promote|Go live)/ })).toBeNull();
    expect(items(await menu(user, 'v1'))).toEqual(['Retire', 'Disable']);
    await user.keyboard('{Escape}');
    expect(screen.getByRole('button', { name: 'Publish' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Test draft' })).toBeTruthy();
  });

  it.each([
    ['not run', undefined, null, 'Run gate'],
    ['passed, not in test', 'passed', null, 'Promote to test'],
    ['passed, in test', 'passed', 'v002', 'Go live'],
    ['failed, in test', 'failed', 'v002', 'Run gate'],
  ] as const)('picks the next step for a candidate: gate %s', async (_name, status, test, next) => {
    resetWorkflowsFixture();
    const o = fixtureControl.objects.find((x) => x.name === 'strict_bank');
    const gate = o?.gates['v002'];
    if (!o || !gate) throw new Error('fixture changed');
    o.test = test;
    if (status === undefined) delete o.gates['v002'];
    else gate.status = status;
    setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
    setFixtureUser('admin');
    renderApp('/workflows/guardrail/strict_bank');
    await screen.findByTestId('wf-version-v002');
    expect(await row('v2').findByRole('button', { name: next })).toBeTruthy();
    expect(row('v2').getAllByRole('button', { name: /^(Run gate|Promote|Go live)/ })).toHaveLength(1);
  });

  it('gives a supervisor read, Reject and Disable only', async () => {
    const user = userEvent.setup();
    await open('/workflows/guardrail/strict_bank', 'supervisor');
    expect(items(await menu(user, 'v1'))).toEqual(['Disable']);
    await user.keyboard('{Escape}');
    expect(items(await menu(user, 'v2'))).toEqual(['Reject']);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('button', { name: /^(Run gate|Promote|Go live)/ })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Publish' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Test draft' })).toBeNull();
  });

  it('blocks Promote to test when the gate failed, saying why', async () => {
    const user = userEvent.setup();
    await open('/workflows/flow/lost_card');
    await screen.findAllByText('Gate failed');
    const m = await menu(user, 'v1');
    expect(within(m).getByRole('menuitem', { name: 'Promote to test' }).getAttribute('aria-disabled')).toBe('true');
    expect(within(m).getByText(/The gate failed/)).toBeTruthy();
  });

  it('keeps a specialist from going live until its impact is opened, and the impact read only runs on open', async () => {
    const user = userEvent.setup();
    await open('/workflows/agent/card_helper');
    const impactCalls = () => fixtureControl.calls.filter((c) => c.url.includes('/impact'));
    const live = await row('v2').findByRole('button', { name: 'Go live' });
    expect(live.getAttribute('aria-disabled')).toBe('true');
    expect(within(await menu(user, 'v2')).getByText('Open the specialist impact first')).toBeTruthy();  // split
    await user.keyboard('{Escape}');
    expect(impactCalls()).toEqual([]);
    const panel = screen.getByRole('region', { name: 'Specialist impact' });
    await user.click(within(panel).getByRole('button', { name: 'Show the flows that use this specialist' }));
    expect(await within(panel).findByText('main_line')).toBeTruthy();
    expect(impactCalls().map((c) => c.url)).toEqual(['/api/studio/blocks/agent/card_helper/impact?version=v002']);
    expect(row('v2').getByRole('button', { name: 'Go live' }).getAttribute('aria-disabled')).toBeNull();
  });

  it('draws a studio flow in the Definition panel', async () => {
    await open('/workflows/flow/lost_card');
    const panel = screen.getByRole('region', { name: 'Definition' });
    expect(await within(panel).findByRole('group', { name: 'Flow canvas' })).toBeTruthy();
  });
});

describe('workflow detail: each step sends the right request', () => {
  it('tests the draft and publishes it with If-Match on the rev', async () => {
    const user = userEvent.setup();
    await open();
    await user.click(screen.getByRole('button', { name: 'Test draft' }));
    expect(await screen.findByText('No problems found.')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Publish' }));
    expect(await screen.findByText('Published v3.')).toBeTruthy();
    const [publish] = posts('/publish');
    expect(publish?.headers['If-Match']).toBe('"3"');
    expect(publish?.headers['Idempotency-Key']).toMatch(/^[0-9a-f-]{36}$/);
    expect(await screen.findByTestId('wf-version-v003')).toBeTruthy();
  });

  it('discards the draft only after the id is typed, with If-Match on the rev, and keeps the versions', async () => {
    const user = userEvent.setup();
    await open();
    await user.click(screen.getByRole('button', { name: 'Discard draft' }));
    const dialog = await screen.findByRole('dialog', { name: 'Discard the draft of strict_bank' });
    const confirm = within(dialog).getByRole('button', { name: 'Discard draft' });
    expect(confirm.getAttribute('aria-disabled') === 'true' || confirm.hasAttribute('disabled')).toBe(true);
    await user.type(within(dialog).getByRole('textbox'), 'strict_bank');
    await user.click(confirm);
    expect(await screen.findByText('Draft of strict_bank discarded.')).toBeTruthy();
    const [del] = fixtureControl.calls.filter((c) => c.method === 'DELETE');
    expect(del?.url).toBe('/api/studio/blocks/guardrail/strict_bank/draft');
    expect(del?.headers['If-Match']).toBe('"3"');
    expect(screen.getByTestId('wf-version-v001')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Discard draft' })).toBeNull();
  });

  it('offers no Discard draft to a role that cannot save drafts', async () => {
    await open('/workflows/guardrail/strict_bank', 'supervisor');
    expect(screen.queryByRole('button', { name: 'Discard draft' })).toBeNull();
  });

  it('lists the issues when the draft is not valid, from the test and from publish', async () => {
    const user = userEvent.setup();
    await open('/workflows/flow/lost_card');
    await user.click(screen.getByRole('button', { name: 'Test draft' }));
    expect(await screen.findByText('1 problem found')).toBeTruthy();
    expect(screen.getByText('No connection leads to this step.')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Publish' }));
    expect(await screen.findByText('The studio found 1 problem.')).toBeTruthy();
  });

  it('says someone changed it on a 412, with a reload', async () => {
    const user = userEvent.setup();
    await open();
    const o = fixtureControl.objects.find((x) => x.name === 'strict_bank');
    if (o?.draft) o.draft.rev = 4;
    await user.click(screen.getByRole('button', { name: 'Publish' }));
    expect(await screen.findByText('Someone changed this.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Reload' })).toBeTruthy();
  });

  it('runs the gate with confirm true', async () => {
    const user = userEvent.setup();
    await open('/workflows/flow/lost_card');
    await choose(user, 'v1', 'Run gate');
    const dialog = await screen.findByRole('dialog', { name: 'Run the gate on lost_card v1' });
    expect(within(dialog).getByText(/Model evals are not run/)).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Run gate' }));
    expect(await screen.findByText('Gate failed on v1.')).toBeTruthy();
    expect(posts('/versions/v001/gate').map((c) => c.body)).toEqual([{ confirm: true }]);
  });

  it('a gate still queued or running is reported as started, not failed (an agent gate answers queued)', () => {
    expect(messages.done.gate('v1', 'queued')).toBe('Gate started on v1. The model evals run in the background.');
    expect(messages.done.gate('v1', 'running')).toBe('Gate started on v1. The model evals run in the background.');
    expect(messages.done.gate('v1', 'failed')).toBe('Gate failed on v1.');
    expect(messages.done.gate('v1', 'passed')).toBe('Gate passed on v1.');
  });

  it("says an agent's gate also runs its test scenarios against the model", async () => {
    const user = userEvent.setup();
    await open('/workflows/agent/card_helper');
    await choose(user, 'v2', 'Run gate');
    const dialog = await screen.findByRole('dialog', { name: 'Run the gate on card_helper v2' });
    expect(within(dialog).getByText(/test scenarios run against the model/)).toBeTruthy();
    expect(within(dialog).queryByText(/Model evals are not run/)).toBeNull();
  });

  it('goes live with If-Match on the sha, asks for the password, and retries once with the same key', async () => {
    const user = userEvent.setup();
    await open();
    await choose(user, 'v2', 'Go live');
    const dialog = await screen.findByRole('dialog', { name: 'Go live with strict_bank v2' });
    expect(within(dialog).getByText(/v1 is retired/)).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Go live' }));
    expect(await screen.findByRole('dialog', { name: 'Confirm it is you to go live with strict_bank v2' })).toBeTruthy();
    await stepUp(user);
    expect(await screen.findByText('v2 is live in the studio.')).toBeTruthy();
    const calls = posts('/versions/v002/promote/live');
    expect(calls).toHaveLength(2);
    expect(calls.map((c) => c.headers['If-Match'])).toEqual([`"${SHA2()}"`, `"${SHA2()}"`]);
    expect(calls[0]?.headers['Idempotency-Key']).toBe(calls[1]?.headers['Idempotency-Key']);
    await waitFor(() => { expect(within(screen.getByTestId('wf-version-v001')).getByText('Retired')).toBeTruthy(); });
  });

  it('rolls back to an older version as a new candidate', async () => {
    const user = userEvent.setup();
    await open('/workflows/guardrail/strict_bank', 'admin', { fresh: true });
    await choose(user, 'v2', 'Roll back to this');
    const dialog = await screen.findByRole('dialog', { name: 'Roll back strict_bank to v2' });
    expect(within(dialog).getByText(/must|passes the gate/)).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Roll back to this' }));
    expect(await screen.findByText('Rolled back: v3 is a new candidate.')).toBeTruthy();
    expect(posts('/rollback').map((c) => c.body)).toEqual([{ to: 'v002' }]);
  });

  it('retires the live version with a reason code and If-Match on its sha', async () => {
    const user = userEvent.setup();
    await open('/workflows/guardrail/strict_bank', 'admin', { fresh: true });
    await choose(user, 'v1', 'Retire');
    const dialog = await screen.findByRole('dialog', { name: 'Retire strict_bank v1' });
    await pickOption(user, within(dialog).getByRole('combobox', { name: 'Reason' }), 'superseded');
    await user.click(within(dialog).getByRole('button', { name: 'Retire' }));
    expect(await screen.findByText('v1 is retired.')).toBeTruthy();
    const [call] = posts('/versions/v001/retire');
    expect(call?.body).toEqual({ reason_code: 'superseded' });
    expect(call?.headers['If-Match']).toBe(`"${fixtureControl.objects[0]?.versions[0]?.sha256 ?? ''}"`);
  });

  it('lets a supervisor disable the live version with a reason, after the password', async () => {
    const user = userEvent.setup();
    await open('/workflows/guardrail/strict_bank', 'supervisor');
    await choose(user, 'v1', 'Disable');
    const dialog = await screen.findByRole('dialog', { name: 'Disable strict_bank v1' });
    await pickOption(user, within(dialog).getByRole('combobox', { name: 'Reason' }), 'incident');
    await user.click(within(dialog).getByRole('button', { name: 'Disable' }));
    await stepUp(user);
    expect(await screen.findByText('v1 is disabled.')).toBeTruthy();
    expect(posts('/versions/v001/disable').map((c) => c.body)).toEqual([{ reason_code: 'incident' }, { reason_code: 'incident' }]);
  });

  it('shows a second step_up_required as an error, with no second password dialog', async () => {
    const user = userEvent.setup();
    await open();
    setTransport(async (r) => {
      const answer = await workflowsLayer(r);
      if (r.url.endsWith('/stepup') && answer?.ok) fixtureControl.grant = null;
      return answer ?? fixtureTransport(r);
    });
    await choose(user, 'v2', 'Go live');
    const dialog = await screen.findByRole('dialog', { name: 'Go live with strict_bank v2' });
    await user.click(within(dialog).getByRole('button', { name: 'Go live' }));
    await stepUp(user);
    expect(await within(dialog).findByText('The password check did not hold. Try the step again.')).toBeTruthy();
    expect(posts('/versions/v002/promote/live')).toHaveLength(2);
    expect(screen.queryByRole('dialog', { name: /^Confirm it is you/ })).toBeNull();
  });
});

describe('workflow detail: one flow designer, no second person', () => {
  const FREEZE = '/workflows/flow/card_freeze';
  const sha = (v: number) => fixtureControl.objects.find((o) => o.name === 'card_freeze')?.versions[v - 1]?.sha256 ?? '';

  it('needs no approval step: Go live is open once the gate and test pass', async () => {
    const user = userEvent.setup();
    await open(FREEZE);
    const live = await row('v1').findByRole('button', { name: 'Go live' });
    expect(live.getAttribute('aria-disabled')).toBeNull();
    expect(items(await menu(user, 'v1'))).not.toContain('Approve');
  });

  it('lets the flow designer reject (discard) a candidate with a reason code, after the password for that one request', async () => {
    const user = userEvent.setup();
    await open(FREEZE);
    await choose(user, 'v1', 'Reject');
    const dialog = await screen.findByRole('dialog', { name: 'Reject card_freeze v1' });
    await pickOption(user, within(dialog).getByRole('combobox', { name: 'Reason' }), 'wording');
    await user.click(within(dialog).getByRole('button', { name: 'Reject' }));
    await stepUp(user);
    expect(await screen.findByText('v1 is rejected.')).toBeTruthy();
    const calls = posts('/versions/v001/reject');
    expect(calls.map((c) => c.body)).toEqual([{ reason_code: 'wording' }, { reason_code: 'wording' }]);
    expect(calls.map((c) => c.headers['If-Match'])).toEqual([`"${sha(1)}"`, `"${sha(1)}"`]);
    await waitFor(() => { expect(within(screen.getByTestId('wf-version-v001')).getByText('Rejected')).toBeTruthy(); });
  });

  it('splits traffic on an agent in test, shows the share, and stops it', async () => {
    const user = userEvent.setup();
    await open('/workflows/agent/card_helper');
    await user.click(within(screen.getByRole('region', { name: 'Specialist impact' })).getByRole('button'));
    await within(screen.getByRole('region', { name: 'Specialist impact' })).findByText(/flow/i);
    await choose(user, 'v2', 'Split traffic');
    const dialog = await screen.findByRole('dialog', { name: 'Send a share of calls to card_helper v2' });
    const share = within(dialog).getByRole('spinbutton');
    await user.clear(share);
    await user.type(share, '25');
    await user.click(within(dialog).getByRole('button', { name: 'Split traffic' }));
    await stepUp(user);
    expect(await screen.findByText('v2 gets 25% of new calls.')).toBeTruthy();
    expect((await screen.findAllByText('Trial v2: 25%')).length).toBeGreaterThan(0);
    await choose(user, 'v2', 'Stop split');
    await user.click(within(await screen.findByRole('dialog', { name: 'Stop sending calls to card_helper v2' })).getByRole('button', { name: 'Stop split' }));
    await stepUp(user);
    expect(await screen.findByText('v2 gets no calls now.')).toBeTruthy();
    await waitFor(() => { expect(screen.queryByText('Trial v2: 25%')).toBeNull(); });
    expect(posts('/versions/v002/promote/canary').at(-1)?.body).toEqual({ share: 0 });
  });

  it('asks for the password again for the next step: a grant pays for one request', async () => {
    const user = userEvent.setup();
    await open();
    await choose(user, 'v2', 'Go live');
    await user.click(within(await screen.findByRole('dialog', { name: 'Go live with strict_bank v2' })).getByRole('button', { name: 'Go live' }));
    await stepUp(user);
    expect(await screen.findByText('v2 is live in the studio.')).toBeTruthy();
    await choose(user, 'v2', 'Disable');
    await user.click(within(await screen.findByRole('dialog', { name: 'Disable strict_bank v2' })).getByRole('button', { name: 'Disable' }));
    expect(await screen.findByRole('dialog', { name: /^Confirm it is you/ })).toBeTruthy();
  });
});

describe('the problem banner', () => {
  const show = (error: unknown) => renderWithProviders(<Problem error={error} />);
  const conflict = (refusal: string) => new ApiError('http', 'x', 409, 'conflict', undefined, { refusal });

  it.each([
    ['gate_missing', 'The gate has not run on this version. Run it first.'],
    ['gate_failed', 'The gate failed on this version.'],
    ['gate_stale', /The gate result is stale/],
    ['not_in_test', 'Only the version in test can go live. Promote it to test first.'],
    ['shared_impact_unseen', 'Open the specialist impact for this version first.'],
    ['in_use', /A live specialist still uses this/],
    ['lock_stale', /no longer current/],
    ['revalidate', /no longer valid/],
    ['state', /not in the right state/],
    ['something_new', /does not know yet/],
  ] as const)('says %s in plain words', (refusal, text) => {
    show(conflict(refusal));
    expect(screen.getByText('This cannot be done now.')).toBeTruthy();
    expect(screen.getByText(text)).toBeTruthy();
  });

  it('lists the issues of an invalid answer, and the refusal issues of a conflict', () => {
    show(new ApiError('http', 'x', 400, 'invalid', undefined, { issues: [{ code: 'bad_screen', path: 'screen', message: 'Screen must be strict.' }] }));
    expect(screen.getByText('The studio found 1 problem.')).toBeTruthy();
    expect(screen.getByText('Screen must be strict.')).toBeTruthy();
    expect(screen.getByText('bad_screen')).toBeTruthy();
  });

  it('reads a stale answer by its status when the code is the studio one', () => {
    show(new ApiError('http', 'x', 412, 'stale_hash'));
    expect(screen.getByText('Someone changed this.')).toBeTruthy();
  });

  it('shows nothing for a cancelled step-up', async () => {
    const { StepUpCancelled } = await import('@/auth');
    const { container } = render(<>{null}</>);
    show(new StepUpCancelled());
    expect(screen.queryByRole('alert')).toBeNull();
    expect(container.textContent).toBe('');
  });
});
