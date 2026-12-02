import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError } from '@/api';
import { retryUnlessClient } from '../queries';
import type { Shown } from './studioSource';

/** No server push yet, so the open draft is polled like the chat. */
const POLL_MS = 3000;

/**
 * The draft the canvas shows. A new confirmed revision replaces it while the editor is clean; with hand edits in it, the edits
 * stay and `behind` names the revision that arrived. `take` lets a revision in anyway (the user's own save, or Discard mine).
 */
export function useDraftSync(name: string, dirty: boolean) {
  const query = useQuery({ ...apiQuery(endpoints.assistantDraft, { params: { kind: 'flow', name } }), refetchInterval: POLL_MS, retry: retryUnlessClient });
  const [shown, setShown] = useState<Shown | null>(null);
  const [taken, setTaken] = useState<number | null>(null);
  const none = query.isError && isApiError(query.error) && query.error.status === 404;
  const live = query.data?.graph != null && !none ? { rev: query.data.rev, graph: query.data.graph } : null;
  // set during render: the first paint of a new revision is already the new one
  if (none && shown !== null) setShown(null);
  else if (live !== null && live.rev !== shown?.rev && (shown === null || !dirty || taken === live.rev)) setShown(live);
  const behind = dirty && live !== null && shown !== null && live.rev !== shown.rev && taken !== live.rev ? live.rev : null;
  return { query, shown, behind, none, take: setTaken };
}
