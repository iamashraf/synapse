/** Friendly names for catalogue fields and events. Anything unlisted shows its raw key. */
import type { Catalogue } from '@/api';
import { messages } from '../messages';

const m = messages.editor;

export function fieldLabel(name: string): string {
  return m.fieldLabels[name] ?? name;
}

/** The label of an event: a fixed one, else `confirm_<tool>`, `handoff_<agent>` or `choice_<x>`, else the raw key. */
export function eventLabel(event: string, catalogue?: Catalogue): string {
  const fixed = m.eventLabels[event];
  if (fixed !== undefined) return fixed;
  if (event.startsWith('confirm_')) {
    const tool = event.slice('confirm_'.length);
    return m.eventPatterns.confirm(catalogue?.tools.find((t) => t.name === tool)?.label ?? tool);
  }
  if (event.startsWith('handoff_')) {
    const agent = event.slice('handoff_'.length);
    return m.eventPatterns.handoff(catalogue?.agents.find((a) => a.id === agent)?.label ?? agent);
  }
  if (event.startsWith('choice_')) return m.eventPatterns.choice(event.slice('choice_'.length));
  return event;
}
