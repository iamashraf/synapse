import type { FlowGraph, FlowIssue } from '@/api';
import { edgeIds } from '../canvas';

export interface Placed {
  /** By step id or edge id, as the canvas, the step list and the inspector read it. */
  readonly byId: Readonly<Record<string, readonly FlowIssue[]>>;
  /** Issues that name no step, or a step this graph does not have. */
  readonly unplaced: readonly FlowIssue[];
}

/**
 * A step issue goes on its node. With an event it goes on that step's edges for the event, if any.
 * `markValid` gives every step and edge without an issue an empty list, which the inspector shows as Valid.
 */
export function placeIssues(graph: FlowGraph, issues: readonly FlowIssue[], markValid: boolean): Placed {
  const keys = edgeIds(graph);
  const ids = new Set(graph.nodes.map((n) => n.id));
  const byId: Record<string, FlowIssue[]> = {};
  if (markValid) for (const id of [...ids, ...keys]) if (id !== null) byId[id] = [];
  const unplaced: FlowIssue[] = [];
  const add = (id: string, found: FlowIssue) => { (byId[id] ??= []).push(found); };
  for (const found of issues) {
    const { step, event } = found;
    if (step === undefined || !ids.has(step)) { unplaced.push(found); continue; }
    const edges = event === undefined ? [] : graph.edges.flatMap((e, i) => (e.from === step && e.event === event && keys[i] ? [keys[i]] : []));
    if (edges.length === 0) add(step, found);
    else for (const id of edges) add(id, found);
  }
  return { byId, unplaced };
}

export const blockingCount = (issues: readonly FlowIssue[]): number => issues.filter((i) => i.severity === 'error').length;
