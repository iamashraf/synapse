/** Plain words for codes and reasons, shared by the call story and the live wall (which loads without the story). */
import { agentLabel } from '@/ui';

/** snake_case codes in plain words, as the explain panel does. */
export const plain = (code: string): string => {
  const text = code.replace(/[_-]/g, ' ').trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
};
export const agentName = (id: string) => plain(agentLabel(id));
/** A watcher's reason cut to its first sentence and at most 12 words: the step's finding keeps the whole reason. */
export const brief = (reason: string): string => {
  const first = reason.trim().split(/(?<=[.!?])\s/)[0] ?? '';
  const words = first.split(/\s+/).filter(Boolean);
  return words.length > 12 ? `${words.slice(0, 12).join(' ').replace(/[,;:.]$/, '')}…` : first;
};
