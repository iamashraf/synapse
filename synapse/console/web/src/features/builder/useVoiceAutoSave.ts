import { useEffect, useRef, useState } from 'react';
import { isApiError, type Proposal } from '@/api';
import { messages as m } from './messages';
import { isDown, isUnconfigured, useAutoSave, type useMessages, type useProposals } from './queries';

const typedStep = (before: unknown): boolean =>
  typeof before === 'object' && before !== null && ((before as { type?: unknown }).type === 'call' || 'set' in before || 'when' in before);

/** The paths where a flow proposal removes or rewrites schema-2 content: the schema, state, a step's set or when, or a call step.
 * A proposal is a whole body, so a typed key the model left out arrives as a removal; it waits for a click, never saved unseen. */
export const typedChanges = (p: Proposal): string[] => p.kind !== 'flow' ? [] : p.diff.changes.flatMap((c) => {
  if (c.op === 'add' || c.path === undefined) return [];
  const [top, , field] = c.path.split('.');
  return top === 'schema' || top === 'state' || (top === 'steps' && (field === 'set' || field === 'when' || (field === undefined && typedStep(c.before)))) ? [c.path] : [];
});
export const dropsTyped = (p: Proposal): boolean => typedChanges(p).length > 0;

/** The next step for a failed save, by the accept route's status (the card maps the same statuses). */
const saveWhy = (e: unknown): string => {
  const status = isApiError(e) ? e.status : undefined;
  return status === 412 ? m.voice.saveStale : status === 409 ? m.voice.saveConflict : status === 400 ? m.voice.saveInvalid : m.voice.saveRetry;
};

/**
 * Voice mode: a valid proposal that shows up while voice is on is saved into the draft, one at a time, through the same accept
 * route as the button. A failed save is skipped (it waits for a click), so the spoken queue never freezes on it.
 * `filter` limits which proposals are saved (a workspace saves only its own flow); undefined saves all.
 */
export function useVoiceAutoSave(
  sid: string,
  proposals: ReturnType<typeof useProposals>,
  filter: ((p: Proposal) => boolean) | undefined,
  thread: ReturnType<typeof useMessages>,
  onDown: (kind: 'down' | 'unconfigured') => void,
) {
  const down = (e: unknown) => { if (isDown(e)) onDown(isUnconfigured(e) ? 'unconfigured' : 'down'); };
  const [voice, setVoice] = useState(false);
  const [saveFailed, setSaveFailed] = useState<string | null>(null);
  const [skip, setSkip] = useState<ReadonlySet<string>>(new Set());
  const tried = useRef(new Set<string>());
  const autoSave = useAutoSave(sid);
  const [waiting, setWaiting] = useState(0);
  const onVoice = (on: boolean) => {
    setVoice(on);
    if (on) setSkip(new Set(proposals.data?.items.map((p) => p.id)));
  };
  const ready = voice ? (proposals.data?.items ?? []).filter((p) => (filter?.(p) ?? true) && p.status === 'staged' && p.issues.length === 0 && !skip.has(p.id)) : [];
  const candidates = ready.filter((p) => !dropsTyped(p));
  /** Names of the proposals voice left for a click because they drop typed flow content; the screen says so. */
  const held = [...new Set(ready.filter(dropsTyped).map((p) => p.name))];
  // only the newest proposal for one draft is saved; an older one would land on the same revision and lose the race
  const toSave = candidates.filter((p, i) => !candidates.slice(i + 1).some((q) => q.kind === p.kind && q.name === p.name));
  // Spoken text waits until the proposals were read after the latest turn and every save is done: the next turn builds on the saved draft.
  const behind = voice && !proposals.isError && proposals.dataUpdatedAt < thread.dataUpdatedAt;
  const hold = voice && (autoSave.isPending || behind || toSave.length > 0);
  useEffect(() => { if (behind && waiting > 0 && !proposals.isFetching) void proposals.refetch({ cancelRefetch: false }); });

  useEffect(() => {
    if (autoSave.isPending) return;
    const p = toSave.find((x) => !tried.current.has(x.id));
    if (p === undefined) return;
    tried.current.add(p.id);
    autoSave.mutateAsync({ id: p.id, changeIds: p.diff.changes.map((c) => c.id), baseRev: p.baseRev }).catch((e: unknown) => {
      setSkip((now) => new Set([...now, p.id]));
      if (isDown(e)) down(e); else setSaveFailed(m.voice.saveFailed(p.name, saveWhy(e)));
    });
  });

  return { voice, onVoice, hold, setWaiting, saveFailed, held, down };
}
