import { screen, waitFor, within } from '@testing-library/react';
import userEvent, { type UserEvent } from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser, type FixtureUserKey } from '@/api/fixtures/control';
import { fixtureCalls } from '@/api/fixtures/data';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { promptsFixture, promptsLayer, resetPromptsFixture, type PromptsScenario } from './fixtureApi';

const serve = () => { setTransport(async (r) => (await promptsLayer(r)) ?? fixtureTransport(r)); };
const open = async (path: string, user: FixtureUserKey = 'admin', scenario: PromptsScenario = 'ok') => {
  resetPromptsFixture(scenario);
  serve();
  setFixtureUser(user);
  renderApp(path);
  await screen.findByRole('heading', { level: 1 });
};
const openAgent = async (agent: string, user: FixtureUserKey = 'admin', scenario: PromptsScenario = 'ok') => {
  await open(`/prompts/${agent}`, user, scenario);
  await screen.findByTestId('prompts-selected');
};
const about = (v: string) => screen.findByRole('region', { name: `About ${v}` });
const posts = (tail: string) => promptsFixture.calls.filter((c) => c.method === 'POST' && c.url.endsWith(tail));
const giveReason = async (user: UserEvent, dialog: HTMLElement, text = 'Shorter fee answer') => {
  await user.type(within(dialog).getByLabelText('Reason'), text);
};
const stepUp = async (user: UserEvent) => {
  const step = await screen.findByRole('dialog', { name: 'Confirm it is you' });
  await user.type(within(step).getByLabelText('Password'), 'fixture-pass');
  await user.click(within(step).getByRole('button', { name: 'Confirm' }));
};

beforeEach(() => { resetPromptsFixture(); });

describe('prompts list', () => {
  it('lists each agent with registry active, running, candidates and the flags as words', async () => {
    await open('/prompts');
    const table = await screen.findByRole('table', { name: 'Prompt agents' });
    const front = within(table).getByTestId('prompts-row-front_door');
    expect(within(front).getByText('v7')).toBeTruthy();
    expect(within(front).getByText('v6')).toBeTruthy();
    expect(within(front).getByText('Pending rollout')).toBeTruthy();
    expect(within(within(table).getByTestId('prompts-row-citation_guard')).getByText('Safety-critical')).toBeTruthy();
    expect(within(within(table).getByTestId('prompts-row-lost_card')).queryByText('Pending rollout')).toBeNull();
    expect(within(within(table).getByTestId('prompts-row-general_help')).getByText('Unknown')).toBeTruthy();
    expect(within(front).getByRole('link', { name: 'Open front_door' }).getAttribute('href')).toBe('/prompts/front_door');
  });

  it('says when call-state is not configured, and when the registry is read-only', async () => {
    await open('/prompts', 'supervisor', 'off');
    expect(await screen.findByText(/call-state is not configured/)).toBeTruthy();
    resetPromptsFixture('read_only');
    await open('/prompts', 'supervisor', 'read_only');
    expect(await screen.findByText('The prompt registry is read-only on this server')).toBeTruthy();
  });
});

describe('prompt detail: what it shows', () => {
  it('shows the rollout strip and the pending-rollout notice when the registry and calls differ', async () => {
    await openAgent('front_door');
    expect(screen.getByTestId('prompts-strip').textContent).toBe('Registry active: v7 · Running in calls: v6');
    expect(screen.getByText(/agents load prompts from the app image/)).toBeTruthy();
    expect(screen.getByText(/a person commits prompts\/registry.json/)).toBeTruthy();
  });

  it('says the running version is unknown when call-state is not reachable, and shows a stale registry check', async () => {
    await openAgent('general_help');
    expect(screen.getByTestId('prompts-strip').textContent).toContain('Running version unknown (call-state not reachable)');
    expect(screen.getByText(/file hash does not match/)).toBeTruthy();
  });

  it('lists versions newest first with state, gate chips, models passed and lineage', async () => {
    await openAgent('front_door');
    const rows = within(screen.getByRole('table', { name: 'Versions' })).getAllByRole('row').slice(1);
    expect(rows.map((r) => r.getAttribute('data-testid'))).toEqual(['prompts-version-v008', 'prompts-version-v007', 'prompts-version-v006', 'prompts-version-v005']);
    expect(within(screen.getByTestId('prompts-version-v007')).getByText('Registry active')).toBeTruthy();
    expect(within(screen.getByTestId('prompts-version-v008')).getByText('Held-out passed')).toBeTruthy();
    const panel = await about('v8');
    expect(within(panel).getByText('Passes on')).toBeTruthy();
    expect(within(panel).getByText('claude-haiku-5-5')).toBeTruthy();
    expect(within(panel).getByText('gepa 0.4.1')).toBeTruthy();
    expect(within(screen.getByTestId('prompts-version-v005')).getByText('not recorded')).toBeTruthy();
  });

  it('shows the parent and the candidate on the same gate checks, and says so when an older gate has no before', async () => {
    const user = userEvent.setup();
    await openAgent('front_door');
    const panel = await screen.findByRole('region', { name: 'Before and after: v7 to v8' });
    expect(within(panel).getByTestId('prompts-before-after').textContent).toBe('Passing checks: 1 of 2 before, 2 of 2 after.');
    const row = within(within(panel).getByRole('table', { name: 'Gate checks, parent and candidate' })).getByText('01-asks-for-verification').closest('tr');
    expect(row?.textContent).toContain('Soft fail');
    expect(row?.textContent).toContain('330 / 310');
    await user.click(screen.getByTestId('prompts-version-v006'));
    const old = await screen.findByRole('region', { name: 'Before and after: v5 to v6' });
    expect(within(old).getByTestId('prompts-before-after').textContent).toContain('no before number');
  });

  it('shows the evidence of a version with worst calls linked to the call page for a supervisor', async () => {
    const user = userEvent.setup();
    await openAgent('front_door', 'supervisor');
    await user.click(screen.getByTestId('prompts-version-v006'));
    const panel = await screen.findByRole('region', { name: 'Evidence for v6' });
    expect(within(panel).getByText('42')).toBeTruthy();
    expect(within(panel).getByText('3 scored calls: 7 yes, 2 partly, 1 no')).toBeTruthy();
    expect(within(panel).getByRole('link', { name: 'Open call a210c0ff' }).getAttribute('href')).toBe('/wall/a210c0ffee0000000000000000000001');
  });

  it('says plainly when a version has no evidence, with the gaps', async () => {
    await openAgent('front_door');
    const panel = await screen.findByRole('region', { name: 'Evidence for v8' });
    expect(within(panel).getByText('No calls recorded with this version yet.')).toBeTruthy();
    expect(within(panel).getByText(/Observer verdicts are not stored yet/)).toBeTruthy();
  });

  it('shows the release history', async () => {
    await openAgent('front_door');
    const table = screen.getByRole('table', { name: 'Release history' });
    expect(within(table).getByText('v6 to v7')).toBeTruthy();
    expect(within(table).getByText('Fraud refusal wording')).toBeTruthy();
  });
});

describe('the diff', () => {
  it('shows prompt text that looks like HTML or markdown as literal text', async () => {
    await openAgent('front_door');
    const diff = await screen.findByTestId('prompts-diff');
    expect(diff.querySelector('script')).toBeNull();
    expect(diff.querySelector('strong')).toBeNull();
    expect(within(diff).getByText('Say <script>alert(1)</script> as plain words if asked.')).toBeTruthy();
    expect(within(diff).getByText('**Bold is not rendered.**')).toBeTruthy();
    expect(promptsFixture.calls.some((c) => c.url.endsWith('/diff?from=v007&to=v008'))).toBe(true);
  });
});

describe('release', () => {
  it('disables Promote with the server reason and shows the gate command when no gate is recorded', async () => {
    await openAgent('lost_card');
    const button = within(await about('v8')).getByRole('button', { name: /Promote/ });
    expect(button.getAttribute('aria-disabled')).toBe('true');
    expect(screen.getAllByText(/no recorded gate report/).length).toBeGreaterThan(0);
    expect(screen.getByText('python -m synapse.evals.promote lost_card v008 --held-out pass --red-team pass --record-only')).toBeTruthy();
  });

  it('promotes after a password check: 403 step_up_required, then the same request once more', async () => {
    const user = userEvent.setup();
    await openAgent('front_door');
    await user.click(within(await about('v8')).getByRole('button', { name: 'Promote' }));
    const dialog = await screen.findByRole('dialog', { name: 'Promote v8?' });
    await giveReason(user, dialog);
    await user.click(within(dialog).getByRole('button', { name: 'Promote' }));
    await stepUp(user);
    expect(await screen.findByText(/v8 is the registry's active version/)).toBeTruthy();
    const sent = posts('/versions/v008/promote');
    expect(sent).toHaveLength(2);
    expect(sent[0]?.body).toEqual({ reason: 'Shorter fee answer' });
    expect(sent[1]?.body).toEqual(sent[0]?.body);
    expect(sent[1]?.headers['If-Match']).toBe(sent[0]?.headers['If-Match']);
    await waitFor(() => { expect(screen.getByTestId('prompts-strip').textContent).toBe('Registry active: v8 · Running in calls: v6'); });
  });

  it('asks a second person for a safety-critical version: the first gets 202 and "Waiting for a second person"', async () => {
    const user = userEvent.setup();
    resetPromptsFixture();
    const guard = promptsFixture.agents.find((a) => a.agent === 'citation_guard');
    const v2 = guard?.versions[1];
    if (v2) v2.requests = [];
    promptsFixture.stepUpFresh = true;
    serve();
    setFixtureUser('admin');
    renderApp('/prompts/citation_guard');
    await user.click(within(await about('v2')).getByRole('button', { name: 'Request release' }));
    const dialog = await screen.findByRole('dialog', { name: 'Request release of v2?' });
    await giveReason(user, dialog);
    await user.click(within(dialog).getByRole('button', { name: 'Request release' }));
    const note = await screen.findByTestId('prompts-approval');
    expect(within(note).getByText('Waiting for a second person')).toBeTruthy();
    expect(await within(note).findByText(/requested by ari/)).toBeTruthy();
    // The one who asked cannot be the second admin.
    expect(within(await about('v2')).getByRole('button', { name: /Request release/ }).getAttribute('aria-disabled')).toBe('true');
  });

  it('offers "Approve and release" to an admin who did not request it', async () => {
    const user = userEvent.setup();
    await openAgent('citation_guard');
    promptsFixture.stepUpFresh = true;
    expect(screen.getByText(/requested by kit, waiting for a second person/)).toBeTruthy();
    await user.click(within(await about('v2')).getByRole('button', { name: 'Approve and release' }));
    const dialog = await screen.findByRole('dialog', { name: 'Approve and release v2?' });
    await giveReason(user, dialog);
    await user.click(within(dialog).getByRole('button', { name: 'Approve and release' }));
    expect(await screen.findByText(/v2 is the registry's active version/)).toBeTruthy();
  });

  it('rolls back the active version with a reason and the chosen outcome, If-Match the active sha', async () => {
    const user = userEvent.setup();
    await openAgent('front_door');
    promptsFixture.stepUpFresh = true;
    await user.click(screen.getByTestId('prompts-version-v007'));
    await user.click(within(await about('v7')).getByRole('button', { name: 'Roll back' }));
    const dialog = await screen.findByRole('dialog', { name: 'Roll back v7?' });
    expect(within(dialog).getByText(/v6 becomes the registry's active version again/)).toBeTruthy();
    const confirm = within(dialog).getByRole('button', { name: 'Roll back' });
    expect(confirm.getAttribute('aria-disabled')).toBe('true'); // no reason yet
    await giveReason(user, dialog, 'Callers complained');
    await user.click(within(dialog).getByRole('radio', { name: 'Reject it' }));
    await user.click(confirm);
    expect(await screen.findByText(/Rolled back. v6 is the registry's active version again./)).toBeTruthy();
    const [sent] = posts('/versions/v007/rollback');
    expect(sent?.body).toEqual({ reason: 'Callers complained', outcome: 'rejected' });
    const active = promptsFixture.agents.find((a) => a.agent === 'front_door')?.versions.find((v) => v.version === 'v007');
    expect(active?.state).toBe('rejected');
  });

  it('shows the read-only registry as the reason on the release buttons', async () => {
    await openAgent('front_door', 'admin', 'read_only');
    expect(within(await about('v8')).getByRole('button', { name: /Promote/ }).getAttribute('aria-disabled')).toBe('true');
    expect(screen.getAllByText('The prompt registry is read-only on this server').length).toBeGreaterThan(1);
  });

  it('gives a supervisor the promote and rollback buttons and the feedback form', async () => {
    const user = userEvent.setup();
    await openAgent('front_door', 'supervisor');
    expect(within(await about('v8')).getByRole('button', { name: /Promote/ })).toBeTruthy();
    await user.click(screen.getByTestId('prompts-version-v007'));
    expect(within(await about('v7')).getByRole('button', { name: /Roll back/ })).toBeTruthy();
    expect(screen.getByRole('form', { name: 'Add feedback' })).toBeTruthy();
  });
});

describe('feedback', () => {
  it('lists feedback and adds a row with code, note, improve and call id', async () => {
    const user = userEvent.setup();
    await openAgent('front_door', 'supervisor');
    await user.click(screen.getByTestId('prompts-version-v007'));
    const panel = await screen.findByRole('region', { name: 'Feedback on v7' });
    expect(within(panel).getByText('Read the whole fee table to the caller.')).toBeTruthy();
    expect(within(panel).getByText('Too long')).toBeTruthy();
    const form = within(panel).getByRole('form', { name: 'Add feedback' });
    await user.type(within(form).getByLabelText('Note'), 'Asked twice for the date of birth');
    expect(within(form).getByText('33 of 200 characters')).toBeTruthy();
    await user.click(within(form).getByLabelText('Improve this'));
    await user.type(within(form).getByLabelText('Call id (optional)'), 'b7e1d00d00000000000000000000000b');
    await user.click(within(form).getByRole('button', { name: 'Add feedback' }));
    expect(await within(panel).findByText('Asked twice for the date of birth')).toBeTruthy();
    const [sent] = posts('/versions/v007/feedback');
    expect(sent?.body).toEqual({ code: 'wrong_answer', note: 'Asked twice for the date of birth', improve: true, call_id: 'b7e1d00d00000000000000000000000b' });
  });

  it('refuses a malformed call id before sending, and leaves an empty one out', async () => {
    const user = userEvent.setup();
    await openAgent('front_door', 'supervisor');
    const form = screen.getByRole('form', { name: 'Add feedback' });
    await user.type(within(form).getByLabelText('Call id (optional)'), 'not-a-call');
    await user.click(within(form).getByRole('button', { name: 'Add feedback' }));
    expect(await within(form).findByText(/A call id is 32 characters/)).toBeTruthy();
    expect(posts('/feedback')).toHaveLength(0);
    await user.clear(within(form).getByLabelText('Call id (optional)'));
    await user.click(within(form).getByRole('button', { name: 'Add feedback' }));
    await waitFor(() => { expect(posts('/feedback')).toHaveLength(1); });
    expect(posts('/feedback')[0]?.body).toEqual({ code: 'wrong_answer', note: '', improve: false });
  });
});

describe('the call page', () => {
  const id = fixtureCalls[0]?.id ?? '';

  it('shows "Prompts used" to a supervisor', async () => {
    await open(`/wall/${id}`, 'supervisor');
    expect((await screen.findByTestId('call-prompts')).textContent).toBe('front_door v6, lost_card v7');
    expect(screen.getByText('Prompts used')).toBeTruthy();
  });

  it('stays quiet when call-state is unavailable', async () => {
    await open(`/wall/${id}`, 'supervisor', 'unavailable');
    await waitFor(() => { expect(promptsFixture.calls.some((c) => c.url.endsWith('/prompts'))).toBe(true); });
    expect(screen.queryByText('Prompts used')).toBeNull();
  });
});
