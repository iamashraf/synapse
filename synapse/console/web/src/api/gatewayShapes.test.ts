/**
 * Bodies the REAL gateway returned (demo-1 preflight capture, 2026-11-13, demo content only).
 * The parsers must accept them; the first version of the flow parser failed on `graph.schema: 1`.
 */
import { describe, expect, it } from 'vitest';
import { parseAcceptResult, parseChatMessages, parseChatSession, parseMessageAck, parseProposals } from './assistantSchemas';
import { parseAcceptHandoff, parseCatalogue, parseFlowList, parseFlowVersion, parseLineList, parseRestore } from './schemas';

const raw = import.meta.glob<string>('/src/api/gatewayShapes/*.json', { query: '?raw', import: 'default', eager: true });
const body = (name: string): unknown => {
  const text = raw[`/src/api/gatewayShapes/${name}.json`];
  if (text === undefined) throw new Error(`missing capture ${name}`);
  return JSON.parse(text);
};

describe('gateway captures', () => {
  it('has every captured body (a stub glob would pass the tests below vacuously)', () => {
    expect(Object.keys(raw)).toHaveLength(7);
  });

  it('parses the desk chat handoff at accept, restore and take-over (tests/test_desk_history_contract.py keeps the capture current)', () => {
    const desk = body('desk-chat') as Readonly<Record<'accept' | 'mine' | 'take_over', unknown>>;
    const roles = (handoff: ReturnType<typeof parseAcceptHandoff>) => (handoff.kind === 'chat' ? handoff.history.map((x) => x.role) : []);
    expect(roles(parseAcceptHandoff(desk.accept))).toEqual(['caller', 'agent', 'caller']);
    expect(roles(parseAcceptHandoff(desk.take_over))).toEqual(['caller', 'agent', 'caller', 'person']);
    const open = parseRestore(desk.mine).open;
    expect(open && roles(open.handoff)).toEqual(['caller', 'agent', 'caller', 'person']);
  });

  it('parses the flow list', () => {
    const list = parseFlowList(body('flows'));
    expect(list.items.length).toBeGreaterThan(0);
  });

  it.each(['flow-version-v001', 'flow-version-v002'])('parses %s and keeps the integer schema as received', (name) => {
    const version = parseFlowVersion(body(name));
    expect(version.graph.schema).toBe(1);
    expect(version.graph.nodes.length).toBeGreaterThan(0);
  });

  it('parses the lines, including a line with no number', () => {
    const lines = parseLineList(body('lines'));
    expect(lines.items[0]?.number).toBeNull();
    expect(lines.items[0]?.flow).toBe('lost_card_line');
  });

  it('parses the catalogue', () => {
    const catalogue = parseCatalogue(body('catalogue'));
    expect(catalogue.stepTypes.length).toBeGreaterThan(0);
  });

  it('parses every builder chat body the real gateway returned (tests/test_console_studio.py keeps the capture current)', () => {
    const chat = body('assistant-chat') as Readonly<Record<'session' | 'ack' | 'messages' | 'proposals' | 'accept', unknown>>;
    expect(parseChatSession(chat.session).id).toBe('s0000000000000001');
    expect(parseMessageAck(chat.ack).messageId).toBe(1);
    expect(parseChatMessages(chat.messages).items.map((x) => x.role)).toEqual(['admin', 'tool', 'assistant']);
    const [proposal] = parseProposals(chat.proposals).items;
    expect(proposal?.diff.changes[0]).toMatchObject({ id: 'c0', path: 'blocked_topics', op: 'add' });
    expect(parseAcceptResult(chat.accept).rev).toBe(1);
  });
});
