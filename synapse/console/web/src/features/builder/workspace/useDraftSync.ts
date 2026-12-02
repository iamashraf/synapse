import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError } from '@/api';
import { formatVersion } from '@/ui';
import { allBlocksQuery } from './allBlocks';
import { retryUnlessClient } from '../queries';
import type { Shown } from './studioSource';

/** No server push yet, so the open draft is polled like the chat. */
const POLL_MS = 3000;

/**
 * The draft the canvas shows. A new confirmed revision replaces it while the editor is clean; with hand edits in it, the edits
 * stay and `behind` names the revision that arrived. `take` lets a revision in anyway (the user's own save, or Discard mine).
 * A flow with a live version and no draft shows that version as revision 0: the first save creates the draft from it.
 * `lost` is true while hand edits stay open on a draft that went away or no longer loads.
 */
export function useDraftSync(name: string, dirty: boolean) {
  const query = useQuery({ ...apiQuery(endpoints.assistantDraft, { params: { kind: 'flow', name } }), refetchInterval: POLL_MS, retry: retryUnlessClient });
  const [shown, setShown] = useState<Shown | null>(null);
  const [taken, setTaken] = useState<number | null>(null);
  const none = query.isError && isApiError(query.error) && query.error.status === 404;
  const blocks = useQuery({ ...allBlocksQuery, enabled: none });
  const liveVersion = none ? blocks.data?.find((b) => b.kind === 'flow' && b.name === name)?.live?.version : undefined;
  const version = useQuery({ ...apiQuery(endpoints.studioFlowVersion, { params: { name, version: liveVersion ?? '' } }), enabled: liveVersion !== undefined });
  const base: Shown | null = liveVersion !== undefined && version.data?.graph != null ? { rev: 0, graph: version.data.graph, live: formatVersion(liveVersion) } : null;
  const baseLoading = none && base === null && (blocks.isPending || (liveVersion !== undefined && version.isPending));
  const draft = query.data?.graph != null && !none ? { rev: query.data.rev, graph: query.data.graph } : null;
  const next = draft ?? (none ? base : null);
  const forbidden = query.isError && isApiError(query.error) && query.error.forbidden;
  const lost: 'gone' | 'unreadable' | null =
    !dirty || shown === null || draft !== null ? null
    : none && shown.rev !== 0 ? 'gone' : query.data !== undefined && query.data.graph == null ? 'unreadable' : forbidden ? 'gone' : null;
  // set during render: the first paint of a new revision is already the new one
  if (next === null && none && !baseLoading && shown !== null && !dirty) setShown(null);
  else if (next !== null && next.rev !== shown?.rev && (shown === null || !dirty || taken === next.rev)) setShown(next);
  const behind = dirty && draft !== null && shown !== null && draft.rev !== shown.rev && taken !== draft.rev ? draft.rev : null;
  return { query, shown, behind, lost, empty: none && base === null && !baseLoading, take: setTaken };
}
