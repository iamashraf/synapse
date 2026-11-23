/**
 * The real `lost_card_line` flow, v004 and v005, transcribed by hand from flows/lost_card_line/*.yaml
 * into the wire shape recorded in gatewayShapes/flow-version-v002.json: step fields on the node (no `on`,
 * no `lines`), one edge per `on` entry in file order, `line` on the edge from the step's `lines` map.
 */
import type { FlowEdge, FlowGraph, FlowNode } from '../types';

const node = (id: string, type: string, rest: Record<string, FlowNode[string]> = {}): FlowNode => ({ ...rest, id, type });
const edge = (from: string, event: string, to: string, line?: string): FlowEdge => ({ from, event, to, ...(line === undefined ? {} : { line }) });

const front = node('front', 'agent', { agent: 'front_door', entry_line: 'GREETING', tools: ['check_verification', 'verify_caller'], max_turns: 500, timeout_s: 1800 });
const freezeConfirm = node('freeze_confirm', 'confirm', { action: 'request_freeze', timeout_s: 120 });
const freeze = node('freeze', 'action', { action: 'freeze_card', timeout_s: 30 });
const human = node('human', 'escalate', { queue: 'general' });
const bye = node('bye', 'end');

const frontEdges = [edge('front', 'handoff_human', 'human'), edge('front', 'handoff_lost_card', 'lost_card', 'TRANSFER_LINE'), edge('front', 'timeout', 'bye'), edge('front', 'max_turns', 'bye')];
const freezeConfirmEdges = [
  edge('freeze_confirm', 'yes', 'freeze'),
  edge('freeze_confirm', 'no', 'lost_card', 'FREEZE_NOT_CONFIRMED'),
  edge('freeze_confirm', 'unclear', 'lost_card', 'FREEZE_NOT_CONFIRMED'),
  edge('freeze_confirm', 'failed', 'lost_card', 'FREEZE_FAILED'),
  edge('freeze_confirm', 'timeout', 'lost_card', 'FREEZE_NOT_CONFIRMED'),
];
const freezeEdges = [edge('freeze', 'ok', 'lost_card', 'FROZEN_LINE'), edge('freeze', 'refused', 'lost_card', 'FREEZE_FAILED'), edge('freeze', 'error', 'lost_card', 'FREEZE_UNKNOWN')];

export const lostCardV4: FlowGraph = {
  schema: 1,
  flow: 'lost_card_line',
  description: 'Front door, then the lost-card team. Freeze is an action step with its own lines. max_turns 500 is a new cap; there is none today. Callers can ask for a person.',
  start: 'front',
  nodes: [
    front,
    node('lost_card', 'agent', { agent: 'lost_card', tools: ['list_cards', 'request_freeze', 'recall_memory'], max_turns: 500, timeout_s: 1800 }),
    freezeConfirm,
    freeze,
    human,
    bye,
  ],
  edges: [
    ...frontEdges,
    edge('lost_card', 'handoff_human', 'human'),
    edge('lost_card', 'handoff_front_door', 'front', 'BACK_AT_MENU'),
    edge('lost_card', 'confirm_request_freeze', 'freeze_confirm', 'READBACK'),
    edge('lost_card', 'timeout', 'bye'),
    edge('lost_card', 'max_turns', 'bye'),
    ...freezeConfirmEdges,
    ...freezeEdges,
  ],
};

export const lostCardV5: FlowGraph = {
  schema: 1,
  flow: 'lost_card_line',
  description: 'Front door, then the lost-card team. Freeze, then an optional replacement order, each with a read-back confirm. Callers can ask for a person.',
  start: 'front',
  nodes: [
    front,
    node('lost_card', 'agent', { agent: 'lost_card', tools: ['list_cards', 'request_freeze', 'order_replacement_card', 'recall_memory'], max_turns: 500, timeout_s: 1800 }),
    freezeConfirm,
    node('order_confirm', 'confirm', { action: 'order_replacement_card', timeout_s: 120 }),
    freeze,
    human,
    bye,
  ],
  edges: [
    ...frontEdges,
    edge('lost_card', 'handoff_human', 'human'),
    edge('lost_card', 'handoff_front_door', 'front', 'BACK_AT_MENU'),
    edge('lost_card', 'confirm_request_freeze', 'freeze_confirm', 'READBACK'),
    edge('lost_card', 'confirm_order_replacement_card', 'order_confirm', 'READBACK'),
    edge('lost_card', 'timeout', 'bye'),
    edge('lost_card', 'max_turns', 'bye'),
    ...freezeConfirmEdges,
    edge('order_confirm', 'yes', 'lost_card'),
    edge('order_confirm', 'no', 'lost_card'),
    edge('order_confirm', 'unclear', 'lost_card'),
    edge('order_confirm', 'failed', 'lost_card'),
    edge('order_confirm', 'timeout', 'lost_card'),
    ...freezeEdges,
  ],
};
