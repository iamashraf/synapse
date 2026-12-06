import { describe, expect, it } from 'vitest';
import type { FlowGraph, FlowIssue } from '@/api';
import { parseFlowGraph } from '@/api/schemas';
import { issueSentence, locate, pathWords } from './issueText';

const graph: FlowGraph = parseFlowGraph({
  schema: 2,
  flow: 'card_lost',
  description: '',
  start: 'lost_card',
  state: {
    card_kind: { type: 'enum', values: ['debit', 'credit'], default: 'debit', reducer: 'last' },
    tier: { type: 'str', default: 'x', reducer: 'last' },
    tries: { type: 'int', default: true, reducer: 'latch' },
    flag: { type: 'bool', default: false, reducer: 'last', values: ['a'] },
  },
  nodes: [
    { id: 'lost_card', type: 'agent', set: { timeout: { tries: 'x', ghost: 1 } }, when: { max_turns: [{ key: 'card_kind', eq: 'credit', to: 'bye' }, { key: 'card_kind', eq: 'platinum', to: 'bye' }, { key: 'card_kind', to: 'bye' }, { key: 'card_kind', eq: 'credit', to: 'nowhere' }] } },
    { id: 'handover', type: 'call', flow: 'dispute_line', carry: ['card_kind', 'ghost'] },
    { id: 'bye', type: 'end' },
  ],
  edges: [{ from: 'lost_card', event: 'max_turns', to: 'bye' }],
});

const issue = (code: string, path: string | undefined, message = 'server words', step?: string): FlowIssue => ({ code, severity: 'error', message, ...(path === undefined ? {} : { path }), ...(step === undefined ? {} : { step }) });
const say = (code: string, path: string | undefined, message?: string) => issueSentence(issue(code, path, message), graph);

describe('issue sentences', () => {
  it('maps each state code to a plain sentence built from the graph, never the server text', () => {
    expect(say('state_key_reserved', 'state.tier')).toBe('tier is a system key: the call record owns it. Pick another name, for example card_tier.');
    expect(say('state_default_wrong', 'state.tries.default')).toBe('Starts as must be a whole number.');
    expect(say('state_values_wrong', 'state.flag.values')).toBe('Only a list has values. Change flag to a list, or remove its values.');
    expect(say('state_reducer_wrong', 'state.tries.reducer')).toBe('Stays on works on yes or no only.');
    expect(say('state_key_undeclared', 'steps.lost_card.set.timeout.ghost')).toBe('lost_card sets ghost, but this flow has no key ghost. Declare it, or pick another key.');
    expect(say('state_key_undeclared', 'steps.handover.carry.1')).toBe('handover carries ghost, but this flow has no key ghost. Declare it, or remove it.');
    expect(say('state_value_wrong', 'steps.lost_card.when.max_turns.1.eq')).toBe('card_kind has no value platinum. Pick debit or credit.');
    expect(say('state_value_wrong', 'steps.lost_card.set.timeout.tries')).toBe('tries is a number. Use a whole number.');
    expect(say('set_no_edge', 'steps.lost_card.set.timeout')).toBe('lost_card has no timeout connection, so this set or route never runs.');
    expect(say('when_not_bool', 'steps.lost_card.when.max_turns.2.key')).toBe('"If card_kind" needs a value: card_kind is a list, not yes or no.');
    expect(say('when_duplicate', 'steps.lost_card.when.max_turns.3')).toBe('Route 1 already checks card_kind is credit, so this route never runs.');
    expect(say('target_missing', 'steps.lost_card.when.max_turns.3.to')).toBe('This route goes to nowhere, which is not a step. Pick another step.');
    expect(say('call_unknown_flow', 'steps.handover.flow')).toBe('dispute_line has no active version to call. Publish it first, or pick another flow.');
  });

  it('reads the call chain as flow ids only, and drops it when the text is not in the known shape', () => {
    expect(say('call_cycle', 'steps.handover.flow', 'calls go round in a circle: card_lost, dispute_line, card_lost')).toBe('These calls form a circle: card_lost, dispute_line, card_lost.');
    expect(say('call_too_deep', 'steps.handover.flow', 'calls go 4 flows deep (card_lost, a, b, c, d); at most 3 are allowed')).toBe('These calls go too deep: card_lost, a, b, c, d. At most 3 are allowed.');
    expect(say('call_cycle', 'steps.handover.flow', 'calls go round in a circle: <b>x</b>')).toBe('These calls form a circle.');
  });

  it('keeps the server text for a code it has no sentence for', () => {
    expect(say('missing_field', undefined, 'Step x needs a tool.')).toBe('Step x needs a tool.');
  });
});

describe('field paths', () => {
  it('reads a path as words', () => {
    expect(pathWords('state.tier')).toEqual(['Flow state', 'tier']);
    expect(pathWords('state.tier.default')).toEqual(['Flow state', 'tier', 'Starts as']);
    expect(pathWords('steps.lost_card.when.max_turns.0.eq')).toEqual(['lost_card', 'Connections', 'max_turns', 'Route 1', 'Value']);
    expect(pathWords('steps.lost_card.set.timeout.tries')).toEqual(['lost_card', 'Connections', 'timeout', 'Set', 'tries']);
    expect(pathWords('steps.handover.carry.0')).toEqual(['handover', 'Parameters', 'Keys to carry']);
    expect(pathWords('steps.handover.flow')).toEqual(['handover', 'Parameters', 'Flow to call']);
    expect(pathWords('schema')).toEqual([]);
  });

  it('locates the control a path names', () => {
    expect(locate('state.tier.default')).toEqual({ kind: 'state', key: 'tier' });
    expect(locate('steps.lost_card.when.max_turns.0.eq')).toEqual({ kind: 'step', step: 'lost_card', tab: 'connections' });
    expect(locate('steps.lost_card.set.timeout.tries')).toEqual({ kind: 'step', step: 'lost_card', tab: 'connections' });
    expect(locate('steps.handover.carry.0')).toEqual({ kind: 'step', step: 'handover', tab: 'parameters' });
    expect(locate('schema')).toBeNull();
    expect(locate(undefined)).toBeNull();
  });
});
