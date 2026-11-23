/**
 * Three real flows for canvas geometry tests, transcribed by hand from flows/account_line/v001.yaml,
 * flows/general_line/v002.yaml and flows/main_line/v005.yaml in the same wire shape as lostCardLine.ts:
 * step fields on the node, one edge per `on` entry in file order, `line` from the step's `lines` map.
 */
import type { FlowEdge, FlowGraph, FlowNode } from '../types';

const node = (id: string, type: string, rest: Record<string, FlowNode[string]> = {}): FlowNode => ({ ...rest, id, type });
const edge = (from: string, event: string, to: string, line?: string): FlowEdge => ({ from, event, to, ...(line === undefined ? {} : { line }) });
const agent = (id: string, name: string, tools: string[], extra: Record<string, FlowNode[string]> = {}) => node(id, 'agent', { agent: name, ...extra, tools, max_turns: 200, timeout_s: 1800 });

/** A line from front to bye passes the account step: the level skip. */
export const accountLineV1: FlowGraph = {
  schema: 1,
  flow: 'account_line',
  description: 'DRAFT demo-2 account case. Front door verifies, lost_card agent (the only one implementing the balance and transactions tools) answers; read-only, no dispute.',
  start: 'front',
  nodes: [
    agent('front', 'front_door', ['check_verification', 'verify_caller'], { entry_line: 'GREETING' }),
    agent('account', 'lost_card', ['check_balance', 'list_transactions']),
    node('bye', 'end'),
  ],
  edges: [
    edge('front', 'handoff_lost_card', 'account', 'TRANSFER_LINE'), edge('front', 'timeout', 'bye'), edge('front', 'max_turns', 'bye'),
    edge('account', 'handoff_front_door', 'front', 'BACK_AT_MENU'), edge('account', 'timeout', 'bye'), edge('account', 'max_turns', 'bye'),
  ],
};

/** Lines from front to human and bye pass under the help step's attachment row. */
export const generalLineV2: FlowGraph = {
  schema: 1,
  flow: 'general_line',
  description: 'Branch hours and fees. Front door, then general_help answering from the knowledge base. No bank tools, no verification. Callers can ask for a person.',
  start: 'front',
  nodes: [
    agent('front', 'front_door', [], { entry_line: 'GREETING' }),
    agent('help', 'general_help', ['search_knowledge']),
    node('human', 'escalate', { queue: 'general' }),
    node('bye', 'end'),
  ],
  edges: [
    edge('front', 'handoff_human', 'human'), edge('front', 'handoff_general_help', 'help', 'TRANSFER_LINE'), edge('front', 'timeout', 'bye'), edge('front', 'max_turns', 'bye'),
    edge('help', 'handoff_human', 'human'), edge('help', 'handoff_front_door', 'front', 'BACK_AT_MENU'), edge('help', 'timeout', 'bye'), edge('help', 'max_turns', 'bye'),
  ],
};

/** The live front-door line: four specialists that hand across, and fan-in to human and bye. */
export const mainLineV5: FlowGraph = {
  schema: 1,
  flow: 'main_line',
  description: 'Front door, then any specialist (lost card, products and loans, general help); each can hand back to the front door or across. Callers can ask for a person.',
  start: 'front',
  nodes: [
    agent('front', 'front_door', ['check_verification', 'verify_caller', 'forget_me'], { entry_line: 'GREETING' }),
    agent('lost_card', 'lost_card', ['list_cards', 'request_freeze', 'recall_memory', 'check_balance', 'list_transactions', 'order_replacement_card']),
    node('freeze_confirm', 'confirm', { action: 'request_freeze', timeout_s: 120 }),
    node('order_confirm', 'confirm', { action: 'order_replacement_card', timeout_s: 120 }),
    agent('products_loans', 'products_loans', ['search_knowledge']),
    agent('general_help', 'general_help', ['search_knowledge']),
    node('human', 'escalate', { queue: 'general' }),
    node('bye', 'end'),
  ],
  edges: [
    edge('front', 'handoff_human', 'human'), edge('front', 'handoff_lost_card', 'lost_card', 'TRANSFER_LINE'), edge('front', 'handoff_products_loans', 'products_loans', 'TRANSFER_LINE'),
    edge('front', 'handoff_general_help', 'general_help', 'TRANSFER_LINE'), edge('front', 'timeout', 'bye'), edge('front', 'max_turns', 'bye'),
    edge('lost_card', 'handoff_human', 'human'), edge('lost_card', 'handoff_front_door', 'front', 'BACK_AT_MENU'), edge('lost_card', 'handoff_products_loans', 'products_loans', 'TRANSFER_LINE'),
    edge('lost_card', 'handoff_general_help', 'general_help', 'TRANSFER_LINE'), edge('lost_card', 'confirm_request_freeze', 'freeze_confirm', 'READBACK'),
    edge('lost_card', 'confirm_order_replacement_card', 'order_confirm'), edge('lost_card', 'timeout', 'bye'), edge('lost_card', 'max_turns', 'bye'),
    ...['yes', 'no', 'unclear', 'failed', 'timeout'].map((e) => edge('freeze_confirm', e, 'lost_card')),
    ...['yes', 'no', 'unclear', 'failed', 'timeout'].map((e) => edge('order_confirm', e, 'lost_card')),
    edge('products_loans', 'handoff_human', 'human'), edge('products_loans', 'handoff_front_door', 'front', 'BACK_AT_MENU'), edge('products_loans', 'handoff_lost_card', 'lost_card', 'TRANSFER_LINE'),
    edge('products_loans', 'handoff_general_help', 'general_help', 'TRANSFER_LINE'), edge('products_loans', 'timeout', 'bye'), edge('products_loans', 'max_turns', 'bye'),
    edge('general_help', 'handoff_human', 'human'), edge('general_help', 'handoff_front_door', 'front', 'BACK_AT_MENU'), edge('general_help', 'handoff_lost_card', 'lost_card', 'TRANSFER_LINE'),
    edge('general_help', 'handoff_products_loans', 'products_loans', 'TRANSFER_LINE'), edge('general_help', 'timeout', 'bye'), edge('general_help', 'max_turns', 'bye'),
  ],
};
