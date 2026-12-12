import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureCallDetails, wireCallDetail } from '@/api/fixtures/data';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderWithProviders } from '@/test/helpers';
import { ExplainPanel } from './ExplainPanel';

const ID = 'a'.repeat(32);
const pin = { agent: 'lost_card', version: 'v007', sha256: 'ab'.repeat(32), flow: 'lost_card_line@3' };
const timing = { seq: 3, at: '2026-12-01T10:00:20Z', end_of_turn_s: 0.6, first_audio_s: 1.2, stt_s: [0.3], llm_ttft_s: [0.8, 0.4], tts_ttfb_s: [], cost_usd: 0.0021 };
const body = (rest: object = {}) => ({
  call_id: ID,
  decisions: 'ok',
  worker: 'ok',
  engine: null,
  memory: { facts: 2, open_items: 1 },
  cost: { roles: [], total_usd: 0.004, unpriced: false },
  turns: [
    { seq: 1, at: '2026-12-01T10:00:05Z', prompt: null, steps: [], grounding: null, timing: null, worker: [], line: null,
      decisions: [{ at: '2026-12-01T10:00:05Z', action: 'otp_verify', outcome: 'refused', reason: 'code wrong', rules: [], step: null, policy_sha256: null }] },
    { seq: 3, at: '2026-12-01T10:00:20Z', prompt: pin, timing, line: 'model_trouble',
      steps: [{ step: 'lost_card', event: 'handoff', at: '2026-12-01T10:00:12Z' }],
      decisions: [{ at: '2026-12-01T10:00:15Z', action: 'guard_flag', outcome: 'allowed', reason: 'guard lock engaged', rules: ['prompt_injection'], step: null, policy_sha256: 'c'.repeat(64) }],
      worker: [{ at: '2026-12-01T10:00:19.500000Z', action: 'turn.model', outcome: 'error', reason: 'first_token_deadline', tool: null },
        { at: '2026-12-01T10:00:19.700000Z', action: 'tools.call', outcome: 'refused', reason: 'tool_cap', tool: 'card_status' }],
      grounding: { status: 'answered', gate_score: 0.82, sources: [{ document: 'Card help', heading_path: 'Lost or stolen', effective_date: '2026-01-01' }],
        checks: { citation: 'pass', figures: 'fail', advice: 'pass', currency: 'not_run' } } },
    { seq: null, at: null, prompt: pin, steps: [], grounding: null, timing: null, worker: [], line: null,
      decisions: [{ at: '2026-12-01T10:00:30Z', action: 'freeze_card', outcome: 'allowed', reason: null, rules: [], step: null, policy_sha256: null }] },
  ],
  ...rest,
});
const answer = (b: unknown, status = 200) => { setTransport(() => Promise.resolve(new Response(JSON.stringify(b), { status, headers: { 'content-type': 'application/json' } }))); };

function row(seq: string): HTMLElement {
  const found = screen.getAllByTestId('call-explain-row').find((r) => r.dataset['seq'] === seq);
  if (!found) throw new Error(`no row ${seq}`);
  return found;
}

beforeEach(() => { setTransport(fixtureTransport); setFixtureUser('supervisor'); });

describe('explain panel', () => {
  it('lists each reply with its prompt and a count of checks, plus what came after the last reply', async () => {
    answer(body());
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    expect(screen.getAllByTestId('call-explain-row').map((r) => r.dataset['seq'])).toEqual(['1', '3', 'after']);
    expect(within(row('1')).getByText('Not recorded')).toBeTruthy();
    expect(within(row('1')).getByText('1 check or action, 1 refused')).toBeTruthy();
    expect(within(row('3')).getByText('Lost card v7')).toBeTruthy();
    expect(within(row('after')).getByText('After the last reply')).toBeTruthy();
  });

  it('shows a status a newer server adds as Unknown, never failing the page or dropping the turn', async () => {
    const b = body({ decisions: 'partial', worker: 'sampled', engine: 'quantum' });
    (b.turns[1] as { grounding: { status: string } }).grounding.status = 'half_answered';
    answer(b);
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    expect(screen.getAllByTestId('call-explain-row')).toHaveLength(3);
    expect(screen.getByTestId('explain-engine').textContent).toBe('Flow engine: Unknown');
    expect(screen.getByText(/^Unknown: this console does not know the state of the checks/)).toBeTruthy();
    expect(screen.getByText(/^Unknown: this console does not know the state of the agent worker/)).toBeTruthy();
    fireEvent.click(within(row('3')).getByRole('button', { name: /^Why the AI replied as it did at / }));
    const dialog = await screen.findByRole('dialog');
    expect(within(within(dialog).getByRole('region', { name: 'Knowledge used' })).getByText('Unknown')).toBeTruthy();
  });

  it('keeps every turn and the review when a newer server sends a new outcome, verdict, review status or staff reason', async () => {
    const b = body({ review: { status: 'deferred' }, reviews: [{ at: null, tool: 'card_status', outcome: 'escalated', reason: 'needs_call', note: null }] });
    const t = b.turns[1] as { worker: { outcome: string }[]; grounding: { checks: { citation: string } } };
    t.worker.forEach((w) => { w.outcome = 'deferred'; });
    t.grounding.checks.citation = 'skipped';
    answer(b);
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    expect(screen.getAllByTestId('call-explain-row')).toHaveLength(3);
    expect(screen.queryByText(/could not read/i)).toBeNull();
  });

  it('does not claim the words are gone while the transcript is not loaded, and the footer admits the transcript words', async () => {
    answer(body());
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    expect(screen.getByText(/masked transcript/)).toBeTruthy();
    expect(screen.queryByText(/Never the caller/)).toBeNull();
  });

  it.each([['uncited', 'Answer not in the documents (no cited source)'], ['model_error', 'Model failed, caller offered a person']])('labels the %s grounding status in plain words', async (status, text) => {
    const b = body();
    (b.turns[1] as { grounding: { status: string } }).grounding.status = status;
    answer(b);
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button', { name: /^Why the AI replied as it did at / }));
    const dialog = await screen.findByRole('dialog');
    expect(within(within(dialog).getByRole('region', { name: 'Knowledge used' })).getByText(text)).toBeTruthy();
  });

  it('opens the drawer for one reply with every section, and gives focus back on Escape', async () => {
    answer(body());
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    const why = within(row('3')).getByRole('button', { name: /^Why the AI replied as it did at / });
    why.focus();
    fireEvent.click(why);
    const dialog = await screen.findByRole('dialog');
    const section = (name: string) => within(dialog).getByRole('region', { name });
    expect(within(section('Prompt in use')).getByText('Lost card v7')).toBeTruthy();
    expect(within(section('Prompt in use')).getByText('Flow lost_card_line@3')).toBeTruthy();
    expect(within(section('Flow steps')).getByText('Moved to Lost card (Handoff)')).toBeTruthy();
    const decision = within(section('Checks and actions')).getByTestId('explain-decision');
    expect(decision.dataset['action']).toBe('guard_flag');
    expect(within(decision).getByText('Message flagged, call locked')).toBeTruthy();
    expect(within(decision).getByText('Locked')).toBeTruthy();
    expect(within(decision).queryByText('Allowed')).toBeNull();
    expect(within(decision).getByText('Reason: Guard lock engaged', { exact: false })).toBeTruthy();
    expect(within(decision).getByText('Guard rules: Prompt injection', { exact: false })).toBeTruthy();
    expect(within(section('Knowledge used')).getByText('Answered from the knowledge base, gate score 0.82')).toBeTruthy();
    expect(within(section('Knowledge used')).getByText('Card help')).toBeTruthy();
    expect(within(section('Knowledge used')).getByText('Citation check: pass')).toBeTruthy();
    expect(within(section('Knowledge used')).getByText('Figures check: fail')).toBeTruthy();
    expect(within(section('Knowledge used')).getByText('Currency check: not run')).toBeTruthy();
    expect(within(section('Timings')).getByText('0.80 + 0.40 s')).toBeTruthy();
    expect(within(section('Timings')).getByText('End-of-turn wait').nextSibling?.textContent).toBe('0.60 s');
    expect(within(section('Timings')).getByText('Turn decision to first audio').nextSibling?.textContent).toBe('1.20 s');
    expect(within(section('Timings')).getByText('-')).toBeTruthy();
    expect(within(section('For the whole call')).getByText('Memory gave 2 facts and 1 open item.')).toBeTruthy();
    expect(within(dialog).getByText('Voice model cost').nextSibling?.textContent).toBe('$0.00210');
    for (const name of ['Prompt', 'Steps and checks', 'Model and cost']) expect(within(dialog).getByRole('heading', { level: 3, name })).toBeTruthy();
    expect(dialog.getAttribute('aria-modal')).toBeNull();
    const head = dialog.querySelector('header');
    if (!head) throw new Error('no drawer header');
    expect(within(head).getByRole('button', { name: 'Close' })).toBeTruthy();
    expect(within(section('The reply')).getByTestId('explain-line').textContent).toBe('A fixed line: Model trouble');
    const [fault, tool] = within(section('Agent worker')).getAllByTestId('explain-worker');
    if (!fault || !tool) throw new Error('two worker rows expected');
    expect(within(fault).getByText('Model reply')).toBeTruthy();
    expect(within(fault).getByText('Failed').className).toContain('tone-warning');
    expect(within(fault).getByText('Reason: First token deadline', { exact: false })).toBeTruthy();
    expect(within(tool).getByText('Tool card_status')).toBeTruthy();
    expect(within(tool).getByText('Refused')).toBeTruthy();
    expect(within(dialog).getByTestId('explain-cost').textContent).toBe('LLM cost $0.00400 across all roles.');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
    expect(document.activeElement).toBe(why);
  });

  it('says "Not recorded" for an empty section, never an empty box or a zero', async () => {
    answer(body());
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('1')).getByRole('button'));
    const dialog = await screen.findByRole('dialog');
    for (const name of ['Prompt in use', 'Flow steps', 'Agent worker', 'Knowledge used', 'Timings']) {
      expect(within(within(dialog).getByRole('region', { name })).getByText('Not recorded for this reply')).toBeTruthy();
    }
    expect(within(within(dialog).getByRole('region', { name: 'The reply' })).getByText('The model\'s own words')).toBeTruthy();
    expect(within(dialog).getByText('Reason: Code wrong', { exact: false })).toBeTruthy();
    expect(within(dialog).getByText('Refused')).toBeTruthy();
  });

  it('names the step a reply was written in when the call did not move', async () => {
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[0], step: 'help' }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('1')).getByRole('button'));
    const steps = within(await screen.findByRole('dialog')).getByRole('region', { name: 'Flow steps' });
    expect(within(steps).getByText('Stayed at Help')).toBeTruthy();
    expect(within(steps).queryByText('Not recorded for this reply')).toBeNull();
  });

  it('shows the queue on an escalation raise', async () => {
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], decisions: [{ at: '2026-12-01T10:00:15Z', action: 'escalation.raise', outcome: 'ok', reason: 'escalation queued', rules: [], step: null, policy_sha256: null, queue: 'general' }] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    const dialog = await screen.findByRole('dialog');
    const esc = within(dialog).getByTestId('explain-decision');
    expect(within(esc).getByText('Escalated to a person')).toBeTruthy();
    expect(within(esc).getByText('Queue: General')).toBeTruthy();
  });
  it('says when a voice match alone allowed the call', async () => {
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], decisions: [{ at: '2026-12-01T10:00:15Z', action: 'voice_verify', outcome: 'allowed', reason: null, rules: [], step: null, policy_sha256: null, admitted_by: 'voice_only' }] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    const dialog = await screen.findByRole('dialog');
    expect(within(within(dialog).getByTestId('explain-decision')).getByText('Allowed by a voice match (demo setting)')).toBeTruthy();
  });
  it('names the person behind a staff move', async () => {
    const turns = body().turns;
    const dec = (action: string, by: string | null) => ({ at: '2026-12-01T10:00:15Z', action, outcome: 'ok', reason: null, rules: [], step: null, policy_sha256: null, by });
    answer(body({ turns: [{ ...turns[1], decisions: [dec('staff.escalation_accept', 'demo-agent-1'), dec('escalation.raise', null)] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    const [accept, raise] = (await screen.findAllByTestId('explain-decision')) as [HTMLElement, HTMLElement];
    expect(within(accept).getByText('A person accepted the call')).toBeTruthy();
    expect(within(accept).getByText('by demo-agent-1')).toBeTruthy();
    expect(within(raise).queryByText(/^by /)).toBeNull();
  });
  it('names the actor of every kind in plain words and says the three stops in a sentence', async () => {
    const turns = body().turns;
    const dec = (action: string, by: string, by_kind: string, extra = {}) => ({ at: '2026-12-01T10:00:15Z', action, outcome: 'ok', reason: null, rules: [], step: null, policy_sha256: null, by, by_kind, ...extra });
    const w = (action: string, reason: string) => ({ at: '2026-12-01T10:00:16Z', action, outcome: 'error', reason, tool: null, by: reason === 'repeat_limit' ? 'repeat_limit' : 'cost_budget', by_kind: 'code' });
    answer(body({ turns: [{ ...turns[1], decisions: [
      dec('staff.wrapup', 'sam', 'person'), dec('freeze_card', 'returns', 'agent', { version: 'v003' }), dec('freeze_card', 'P8', 'rule', { outcome: 'refused' }),
      dec('reply_guard', 'topic_blocked', 'rule'), dec('otp_verify', 'identity_check', 'code'), dec('confirm_freeze', 'caller', 'caller'),
      dec('tool.event', 'result_limit', 'code', { outcome: 'over_limit', reason: 'lookup' })],
    worker: [w('turn.loop', 'repeat_limit'), w('turn.cost', 'cost_limit')] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    const dialog = await screen.findByRole('dialog');
    for (const t of ['by sam', 'by Returns agent v003', 'by Policy P8', 'by Rule: topic blocked', 'by System: identity check', 'by The caller', 'by System: result limit', 'by System: repeat limit', 'by System: cost budget']) {
      expect(within(dialog).getAllByText(t).length).toBeGreaterThan(0);
    }
    expect(within(dialog).getByText('A tool result went over its limit.')).toBeTruthy();
    expect(within(dialog).getByText('The same tool with the same arguments kept being used, so the call went to a person.')).toBeTruthy();
    expect(within(dialog).getByText('The call\'s cost budget was reached, so the call went to a person.')).toBeTruthy();
  });
  it('names a guard row by what happened, a hold and a join, in plain words', async () => {
    const d = (action: string, outcome: string, reason: string) => ({ at: '2026-12-01T10:00:15Z', action, outcome, reason, rules: [], step: null, policy_sha256: null });
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], decisions: [d('guard_flag', 'allowed', 'guard escalation not queued'), d('flow', 'hold', 'hold_limit'), d('joined', 'allowed', 'knowledge')] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    const dialog = await screen.findByRole('dialog');
    const item = (action: string) => {
      const found = within(dialog).getAllByTestId('explain-decision').find((e) => e.dataset['action'] === action);
      if (!found) throw new Error(`no ${action}`);
      return found;
    };
    const [guard, hold, joined] = [item('guard_flag'), item('flow'), item('joined')];
    expect(within(guard).getByText('Escalation not queued').className).toContain('tone-warning');
    expect(within(hold).getByText('On hold').className).toContain('tone-warning');
    expect(within(hold).getByText('Flow held the call')).toBeTruthy();
    expect(within(joined).getByText('Specialist joined the call')).toBeTruthy();
    expect(within(joined).getByText('Allowed')).toBeTruthy();
  });

  it('says in plain words what a studio guardrail did to a reply, without the rule id as a reason', async () => {
    const d = (action: string, outcome: string, reason: string) => ({ at: '2026-12-01T10:00:15Z', action, outcome, reason, rules: [], step: null, policy_sha256: null });
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], decisions: [d('reply_guard', 'refused', 'topic_blocked'), d('reply_guard', 'changed', 'reply_masked'), d('reply_guard', 'changed', 'reply_capped'), d('tool_refused', 'refused', 'input over its limit')] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    const dialog = await screen.findByRole('dialog');
    for (const text of ['A blocked topic stopped part of the reply', 'A masked value was hidden in the reply', 'The sentence cap cut the reply short']) {
      expect(within(dialog).getByText(text)).toBeTruthy();
    }
    expect(within(dialog).queryByText(/topic_blocked|reply_masked/)).toBeNull();
    expect(within(dialog).getByText(/input over its limit/i)).toBeTruthy();
  });

  it('shows bank tool calls, connector gates and people\'s decisions with a calm badge for done', async () => {
    const d = (action: string, outcome: string, reason: string | null) => ({ at: '2026-12-01T10:00:15Z', action, outcome, reason, rules: [], step: null, policy_sha256: null });
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], decisions: [d('get_balance', 'allowed', null), d('tool.connector_call', 'refused', 'not in step'),
      d('staff.escalation_decline', 'ok', 'offer declined'), d('coach', 'allowed', 'coach note stored')] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Balance read')).toBeTruthy();
    expect(within(dialog).getByText('Connector tool gate')).toBeTruthy();
    expect(within(dialog).getByText('A person declined the call')).toBeTruthy();
    expect(within(dialog).getByText('A supervisor coached the AI')).toBeTruthy();
    expect(within(dialog).getByText('Done').className).toContain('tone-verified');
  });

  it('shows the policy rule of a tool call and each tool run with its latency and attempts', async () => {
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], timing: { ...timing, tools: [{ name: 'get_balance', s: 0.21 }, { name: 'lookup_crm', s: 1.5, attempts: 2 }] },
      decisions: [{ at: '2026-12-01T10:00:15Z', action: 'get_balance', outcome: 'allowed', reason: null, rules: [], step: null, policy_sha256: null, rule: 'P7' }] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('P7')).toBeTruthy();
    expect(within(dialog).getByTestId('explain-tool-runs').textContent).toBe('get_balance 0.21 s; lookup_crm 1.50 s, 2 attempts');
  });

  it('names a studio tool, and reports a run that failed as what went wrong', async () => {
    const turns = body().turns;
    const d = (action: string, outcome: string, rule: string) => ({ at: '2026-12-01T10:00:15Z', action, outcome, reason: 'dr_one_hours', rules: [], step: null, policy_sha256: null, rule });
    answer(body({ turns: [{ ...turns[1], worker: [], decisions: [d('tool.check', 'allowed', 'P8M'), d('tool.event', 'failed', 'P8ME')] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    expect(within(screen.getByTestId('story-wrong')).getByText('Tool run (dr_one_hours) failed')).toBeTruthy();
    fireEvent.click(within(row('3')).getByRole('button'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getAllByText('Tool dr_one_hours')).toHaveLength(2);
    expect(within(dialog).getByText('Tool check')).toBeTruthy();
  });

  it('says a tool result over its limit in plain words, and does not call it a failure', async () => {
    const turns = body().turns;
    const d = (action: string, outcome: string, rule: string) => ({ at: '2026-12-01T10:00:15Z', action, outcome, reason: 'refund_amount', rules: [], step: null, policy_sha256: null, rule });
    answer(body({ turns: [{ ...turns[1], worker: [], decisions: [d('tool.event', 'over_limit', 'P8ME')] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    expect(screen.queryByTestId('story-wrong')).toBeNull();
    fireEvent.click(within(row('3')).getByRole('button'));
    expect(within(await screen.findByRole('dialog')).getByText('Tool result over its limit')).toBeTruthy();
  });

  it('shows a one-word refusal of a tool check as its reason, never as a tool name', async () => {
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], worker: [], decisions: [{ at: '2026-12-01T10:00:15Z', action: 'tool.check', outcome: 'refused', reason: 'forbidden', rules: [], step: null, policy_sha256: null }] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    expect(within(screen.getByTestId('story-wrong')).getByText('Tool check was refused')).toBeTruthy();
  });

  it('shows the model and the input and output tokens of a reply', async () => {
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], timing: { ...timing, model: 'claude-sonnet-4-5', input_tokens: 40, cache_read_tokens: 1900, cache_creation_tokens: null, output_tokens: 120 } }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByTestId('explain-model').textContent).toBe('claude-sonnet-4-5');
    expect(within(dialog).getByTestId('explain-tokens').textContent).toBe('40 in (+1900 cached), 120 out');
  });

  it('shows what memory gave a reply by kind, and the hang-up memory writes after the last reply', async () => {
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], timing: { ...timing, memory_reads: { fact: 2, summary: 1 }, memory_sources: [{ kind: 'fact', at: '2026-11-30' }, { kind: 'summary', at: null }] } },
      { ...turns[2], worker: [{ at: '2026-12-01T10:01:00.100000Z', action: 'memory.save', outcome: 'success', reason: 'memory_summary', tool: null }] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    expect(within(await screen.findByRole('dialog')).getByTestId('explain-memory-sources').textContent).toBe(' (fact saved 2026-11-30, summary)');
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Close' }));
    fireEvent.click(within(row('after')).getByRole('button'));
    expect(within(await screen.findByRole('dialog')).getByText('Memory saved')).toBeTruthy();
  });

  it('names who released and who approved the prompt version in use', async () => {
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], prompt: { ...pin, released_by: 'adm-ann', released_at: null, approved_by: 'adm-bob' } }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    expect(within(await screen.findByRole('dialog')).getByTestId('explain-release').textContent).toBe('Released by adm-ann, approved by adm-bob');
  });

  it('lists the flow graph node runs with who decided, the prompt version and the model', async () => {
    answer(body({ engine: 'langgraph', graph: [
      { at: '2026-12-01T10:00:12Z', thread: ID, node: 'lost_card__enter', step: 'lost_card', event: 'handoff', status: 'done', duration_ms: 42,
        agent: 'lost_card', by: { kind: 'assistant', who: null }, prompt: { prompt_id: 'lost_card', prompt_version: 'v009' }, model: 'claude-x', delta: {}, state: {} },
      { at: '2026-12-01T10:00:30Z', thread: ID, node: 'review__wait', step: 'review', event: 'approve', status: 'done', by: { kind: 'staff', who: 'ann' }, delta: {}, state: {} },
    ] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    const table = await screen.findByRole('table', { name: 'Flow graph node runs' });
    expect(within(table).getByText('Lost card v9')).toBeTruthy();
    expect(within(table).getByText('claude-x')).toBeTruthy();
    expect(within(table).getByText('A person (ann)')).toBeTruthy();
    expect(within(table).getByText('The AI')).toBeTruthy();
    expect(within(table).getByText('42 ms')).toBeTruthy();
  });

  it('shows no graph section for a call on the direct engine', async () => {
    answer(body());
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    expect(screen.queryByTestId('explain-graph')).toBeNull();
  });

  it('shows a tool run\'s arguments, outcome and result as the server hid them', async () => {
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], timing: { ...timing, tools: [
      { name: 'request_freeze', s: 0.3, args: { card: 'card-2', confirmed: true, note: 'withheld' }, result: 'withheld' },
      { name: 'lookup_crm', s: 1.1, attempts: 1, outcome: 'ok' },
    ] } }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    expect(within(await screen.findByRole('dialog')).getByTestId('explain-tool-runs').textContent)
      .toBe('request_freeze 0.30 s (card=card-2, confirmed=true, note=withheld) result: withheld; lookup_crm 1.10 s, 1 attempt outcome ok');
  });

  it('says when the gate promoted the prompt version and that no person is recorded', async () => {
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], prompt: { ...pin, released_by: null, released_at: null, approved_by: null, released_how: 'gate' } }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    fireEvent.click(within(row('3')).getByRole('button'));
    expect(within(await screen.findByRole('dialog')).getByTestId('explain-release').textContent).toBe('Promoted by the gate checks, no person recorded');
  });

  it('warns when call-state could not give the checks, and when cost is unavailable', async () => {
    answer(body({ decisions: 'unavailable', cost: null, memory: null }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    expect(await screen.findByText('Checks and actions are missing')).toBeTruthy();
    fireEvent.click(within(row('3')).getByRole('button'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByTestId('explain-cost').textContent).toBe('LLM cost is not available right now.');
    expect(within(dialog).getByText('Memory gave nothing to this call.')).toBeTruthy();
    expect(within(within(dialog).getByRole('region', { name: 'Checks and actions' })).queryByTestId('explain-decision')).toBeNull();
  });

  it('names the flow engine and says when the agent worker trail is missing or not read', async () => {
    answer(body({ engine: 'langgraph', worker: 'unavailable' }));
    const first = renderWithProviders(<ExplainPanel callId={ID} />);
    expect((await screen.findByTestId('explain-engine')).textContent).toBe('Flow engine: LangGraph');
    expect(screen.getByText(/audit trail could not be read or failed its integrity check/)).toBeTruthy();
    expect(within(row('3')).getByText('3 checks and actions, 1 refused')).toBeTruthy();
    first.unmount();
    answer(body({ worker: 'off' }));
    renderWithProviders(<ExplainPanel callId={'d'.repeat(32)} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    expect(screen.queryByTestId('explain-engine')).toBeNull();
    fireEvent.click(within(row('1')).getByRole('button'));
    const dialog = await screen.findByRole('dialog');
    expect(within(within(dialog).getByRole('region', { name: 'Agent worker' })).getByText(/does not read the agent worker/)).toBeTruthy();
  });

  it('has loading, empty, error and forbidden states', async () => {
    answer(body({ turns: [] }));
    const first = renderWithProviders(<ExplainPanel callId={ID} />);
    expect(screen.getByRole('status', { name: 'Loading what the AI did' })).toBeTruthy();
    expect(await screen.findByTestId('call-explain-empty')).toBeTruthy();
    first.unmount();
    answer({ error: { code: 'dependency_down', message: 'x' } }, 503);
    const second = renderWithProviders(<ExplainPanel callId={'b'.repeat(32)} />);
    expect(await screen.findByTestId('call-explain-error', undefined, { timeout: 4000 })).toBeTruthy();
    second.unmount();
    answer({ error: { code: 'forbidden', message: 'x' } }, 403);
    renderWithProviders(<ExplainPanel callId={'c'.repeat(32)} />);
    expect(await screen.findByText('Explanations are visible to supervisors.')).toBeTruthy();
  });

  describe('observers and the post-call review', () => {
    const summary = (observer: string, state: string, expected: number, counts: object) => ({ observer, state, expected, counts });
    const observer = (name: string) => {
      const found = screen.getAllByTestId('explain-observer').find((e) => e.dataset['observer'] === name);
      if (!found) throw new Error(`no ${name}`);
      return found;
    };

    it('names a guard that is not running and partial counts with a timeout', async () => {
      answer(body({ observers: [
        summary('guard', 'not_running', 3, { not_reported: 3 }),
        summary('sentiment', 'ok', 4, { ok: 4 }),
        summary('quality', 'partial', 3, { ok: 2, timeout: 1 }),
        summary('reviewer', 'no_prompt', 1, { no_prompt: 1 }),
      ] }));
      renderWithProviders(<ExplainPanel callId={ID} />);
      await screen.findByTestId('explain-observers');
      expect(observer('guard').textContent).toBe('Guardnot running');
      expect(within(observer('guard')).getByText('not running').className).toContain('tone-warning');
      expect(observer('sentiment').textContent).toBe('Sentimentsaw 4 of 4 lines');
      expect(observer('quality').textContent).toBe('Qualitysaw 2 of 3 lines (1 timed out)');
      expect(observer('reviewer').textContent).toBe('Reviewerno active prompt');
      expect(screen.queryByTestId('explain-observers-down')).toBeNull();
    });

    it('gives one clear notice when no observer reported on the call', async () => {
      answer(body({ observers: ['guard', 'sentiment', 'quality', 'reviewer'].map((n) => summary(n, 'not_running', 1, {})) }));
      renderWithProviders(<ExplainPanel callId={ID} />);
      const down = await screen.findByTestId('explain-observers-down');
      expect(within(down).getByText('The observers did not report on this call')).toBeTruthy();
      expect(within(down).getByText(/could not write without its certificate/)).toBeTruthy();
    });

    it('says nothing about observers when call-state is too old to say', async () => {
      answer(body({ observers: null, review: null }));
      renderWithProviders(<ExplainPanel callId={ID} />);
      await screen.findByRole('table', { name: 'Turns to explain' });
      expect(screen.queryByTestId('explain-observers')).toBeNull();
      expect(screen.queryByTestId('explain-observers-down')).toBeNull();
      expect(screen.queryByText(/not running/)).toBeNull();
      expect(screen.queryByTestId('explain-review')).toBeNull();
      fireEvent.click(within(row('3')).getByRole('button'));
      const dialog = await screen.findByRole('dialog');
      expect(within(dialog).queryByRole('region', { name: 'Observers on this reply' })).toBeNull();
    });

    it.each([
      ['fault', 'the agent made a mistake'], ['done_confirmed', 'request done, caller needed nothing more'], ['done', 'request done'],
      ['nothing_asked', 'caller asked for nothing'], ['declined_ok', 'request rightly not done'], ['left_undone', 'request left undone'],
      ['some_new_rule', 'Some new rule'],
    ])('says in plain words what set the score: %s', async (by, words) => {
      answer(body({ observers: [], review: { status: 'ok', quality: 2, quality_by: by } }));
      renderWithProviders(<ExplainPanel callId={ID} />);
      expect((await screen.findByTestId('explain-review-quality')).textContent).toBe(`Quality 2/5: ${words}`);
    });

    it('shows the review with its score, lists, a question on a line, the partial note and its own cost', async () => {
      answer(body({ observers: [], review: {
        status: 'ok', summary: 'Card frozen after a code check.', quality: 3, went_well: ['Clear read back'], went_badly: ['Slow first reply'],
        questions: [{ seq: 3, about: 'The hand-off was early' }, { seq: null, about: 'No goodbye' }], partial: true,
        model: 'claude-haiku-4-5', input_tokens: 1200, output_tokens: 150, cost_usd: 0.0031,
      } }));
      renderWithProviders(<ExplainPanel callId={ID} />);
      const review = await screen.findByTestId('explain-review');
      expect(within(review).getByText('Card frozen after a code check.')).toBeTruthy();
      expect(within(review).getByTestId('explain-review-quality').textContent).toBe('Quality 3/5');
      expect(within(review).getByText('Clear read back')).toBeTruthy();
      expect(within(review).getByText('Slow first reply')).toBeTruthy();
      expect(within(review).getByText('Line 3: The hand-off was early')).toBeTruthy();
      expect(within(review).getByText('No goodbye')).toBeTruthy();
      expect(within(review).getByTestId('explain-review-partial')).toBeTruthy();
      expect(within(review).getByTestId('explain-review-cost').textContent).toBe('claude-haiku-4-5, 1200 tokens in, 150 out, $0.00310');
    });

    it('marks per reply only the observers that missed a line', async () => {
      const turns = body().turns;
      answer(body({ observers: [], turns: [{ ...turns[1], observed: [
        { observer: 'guard', seq: 2, status: 'ok' }, { observer: 'sentiment', seq: 2, status: 'not_reported' }, { observer: 'quality', seq: 3, status: 'ok' },
      ] }] }));
      renderWithProviders(<ExplainPanel callId={ID} />);
      await screen.findByRole('table', { name: 'Turns to explain' });
      fireEvent.click(within(row('3')).getByRole('button'));
      const dialog = await screen.findByRole('dialog');
      const lines = within(within(dialog).getByRole('region', { name: 'Observers on this reply' })).getAllByTestId('explain-observed');
      expect(lines.map((l) => [l.dataset['observer'], l.dataset['missed']])).toEqual([['guard', 'false'], ['sentiment', 'true'], ['quality', 'false']]);
      const [guard, sentiment] = lines;
      if (!guard || !sentiment) throw new Error('observer lines expected');
      expect(within(sentiment).getByText('not reported (line 2)').className).toContain('tone-warning');
      expect(within(guard).getByText('saw every line')).toBeTruthy();
    });

    it('words an unverifiable quality verdict in plain words', async () => {
      const turns = body().turns;
      answer(body({ observers: [], turns: [{ ...turns[1], quality: { value: 'unverifiable', reason: 'No tool result', tools: [] } }] }));
      renderWithProviders(<ExplainPanel callId={ID} />);
      await screen.findByRole('table', { name: 'Turns to explain' });
      fireEvent.click(within(row('3')).getByRole('button'));
      const dialog = await screen.findByRole('dialog');
      expect(within(within(dialog).getByRole('region', { name: 'Observers on this reply' })).getByTestId('explain-quality').textContent).toBe('Quality could not be checked: No tool result');
    });

    it('shows the quality verdict, its reason and the tool results it was judged against', async () => {
      const turns = body().turns;
      answer(body({ observers: [], turns: [{ ...turns[1], quality: { value: 'weak', reason: 'Hours not in the result', tools: [
        { name: 'search_knowledge', result: 'Branches open 9am to 5pm' }, { name: 'check_balance', result: 'withheld' },
      ] } }] }));
      renderWithProviders(<ExplainPanel callId={ID} />);
      await screen.findByRole('table', { name: 'Turns to explain' });
      fireEvent.click(within(row('3')).getByRole('button'));
      const dialog = await screen.findByRole('dialog');
      const q = within(within(dialog).getByRole('region', { name: 'Observers on this reply' })).getByTestId('explain-quality');
      expect(within(q).getByText('Quality weak: Hours not in the result')).toBeTruthy();
      expect(within(q).getByText('search_knowledge: Branches open 9am to 5pm')).toBeTruthy();
      expect(within(q).getByText('check_balance: withheld')).toBeTruthy();
    });
  });

  it('renders the fixture answer', async () => {
    renderWithProviders(<ExplainPanel callId={ID} />);
    await screen.findByRole('table', { name: 'Turns to explain' });
    expect(screen.getAllByTestId('call-explain-row')).toHaveLength(2);
  });
});

describe('call story', () => {
  it('tells each turn with grants, parallel tools, a model switch and what went wrong', async () => {
    const turn = (seq: number, model: string, rest: object) => ({ seq, at: '2026-12-01T10:00:20Z', prompt: pin, steps: [], worker: [], line: null, grounding: null, decisions: [],
      timing: { ...timing, seq, model }, ...rest });
    const tool = (name: string, from_s: number) => ({ name, s: 1, from_s });
    answer(body({
      gaps: [{ code: 'open_pair', what: 'escalation' }],
      turns: [turn(1, 'small', {}), turn(3, 'big', { cut: true, heard: [2],
        timing: { ...timing, model: 'big', tools: [tool('list_cards', 0), tool('get_balance', 0.5)] },
        decisions: [{ at: null, action: 'request_freeze', outcome: 'refused', reason: null, rules: [], step: null, policy_sha256: null, grant: 'freeze', tier: 'strong_verified', rule: 'P12' }] })],
    }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    const story = await screen.findByTestId('call-story');
    expect(within(story).getByText('Used list_cards (in parallel), get_balance (in parallel)')).toBeTruthy();
    expect(within(story).getByText('Model changed from small to big')).toBeTruthy();
    expect(within(story).getByText(/grant freeze, needs strong_verified, rule P12/)).toBeTruthy();
    const wrong = within(story).getByTestId('story-wrong');
    expect(within(wrong).getByText('The reply was cut off before the caller heard it all')).toBeTruthy();
    expect(within(wrong).getByText('Started and never finished: Escalation')).toBeTruthy();
  });
});

describe('call story voice match', () => {
  it('lists an allowed voice match that has no grant or rule', async () => {
    const turns = body().turns;
    answer(body({ turns: [{ ...turns[1], decisions: [{ at: null, action: 'voice_verify', outcome: 'allowed', reason: null, rules: [], step: null, policy_sha256: null }] }] }));
    renderWithProviders(<ExplainPanel callId={ID} />);
    const story = await screen.findByTestId('call-story');
    expect(within(story).getByText(/Voice match: allowed/)).toBeTruthy();
  });
});

describe('call story words', () => {
  it('shows what the caller said and what the agent said, from the masked transcript', async () => {
    const explain = body({ turns: [{ seq: 3, at: '2026-12-01T10:00:20Z', prompt: pin, steps: [], worker: [], line: null, grounding: null, decisions: [], timing: null, heard: [2] }] });
    const [found] = fixtureCallDetails;
    if (!found) throw new Error('no fixture call');
    const detail = wireCallDetail({ ...found, transcript: [
      { seq: 2, at: '2026-12-01T10:00:10Z', who: 'caller', text: 'I lost my card' },
      { seq: 3, at: '2026-12-01T10:00:20Z', who: 'agent', text: 'I can freeze it' }] });
    setTransport((input) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      return Promise.resolve(new Response(JSON.stringify(url.includes('/explain') ? explain : detail), { status: 200, headers: { 'content-type': 'application/json' } }));
    });
    renderWithProviders(<ExplainPanel callId={ID} />);
    expect(await screen.findByText('Caller said: I lost my card')).toBeTruthy();
    expect(screen.getByText('Lost card v7 said: I can freeze it')).toBeTruthy();
  });
});

describe('flow graph runs after the call', () => {
  const graph = [{ at: '2026-12-01T10:00:20Z', node: 'help__wait', step: 'help', status: 'waiting' }];
  it('reads Waiting while the call is live and Ended once it is over', async () => {
    answer(body({ graph }));
    const first = renderWithProviders(<ExplainPanel callId={ID} live />);
    expect(within(await screen.findByTestId('explain-graph')).getByText('Waiting')).toBeTruthy();
    first.unmount();
    renderWithProviders(<ExplainPanel callId={ID} />);
    const table = await screen.findByTestId('explain-graph');
    expect(within(table).getByText('Ended')).toBeTruthy();
    expect(within(table).queryByText('Waiting')).toBeNull();
  });
});
