import { createContext, useContext, type ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, request, type FlowGraph } from '@/api';
import { useValidation, type EditorSource, type SaveRequest } from '@/features/flows/editor';

/** The draft revision the canvas shows, and what the editor tells the screen about its own save. */
/** `rev` 0 is the live version (`live` names it) of a flow without a draft. */
export interface Shown { readonly rev: number; readonly graph: FlowGraph; readonly live?: string }
export interface Sync { readonly shown: Shown; readonly onSaved: (rev: number) => void }
export const SyncContext = createContext<Sync | null>(null);
const useSync = (): Sync => {
  const sync = useContext(SyncContext);
  if (sync === null) throw new Error('The studio source needs a SyncContext');
  return sync;
};

/** The editor sees one version, always 'draft'; the revision is its sha, so a new revision redraws it in place. */
function StudioLoad({ flow, children }: { readonly flow: string; readonly children: (data: Parameters<Parameters<EditorSource['load']>[0]['children']>[0]) => ReactNode }) {
  const { shown } = useSync();
  return children({ name: flow, version: 'draft', state: 'candidate', sha256: String(shown.rev), graph: shown.graph, layout: null, can: ['flows.draft'] });
}

/** A hand save is a PUT with If-Match: rev (the first one, from the live version, with If-None-Match: *). A refused one (412) refreshes the draft, so the conflict strip shows what moved. */
function useStudioSave() {
  const client = useQueryClient();
  const { onSaved } = useSync();
  return async ({ flow, graph, base }: SaveRequest) => {
    try {
      const { rev } = await request(endpoints.studioDraftSave, { params: { name: flow }, body: { graph }, headers: base.sha256 === '0' ? { 'If-None-Match': '*' } : { 'If-Match': `"${base.sha256}"` } });
      onSaved(rev);
      await client.invalidateQueries({ queryKey: ['assistantDraft'] });
      return { version: String(rev) };
    } catch (error) {
      void client.invalidateQueries({ queryKey: ['assistantDraft'] });
      throw error;
    }
  };
}

/** The studio's own palette and checks: they know the tools, agents and lines the studio will accept. */
export const studioSource: EditorSource = {
  hostConflict: true,
  load: StudioLoad,
  useSave: useStudioSave,
  useCatalogue: () => useQuery(apiQuery(endpoints.studioFlowCatalogue)),
  useValidation: (graph, enabled) => useValidation(graph, enabled, endpoints.studioFlowCheck),
};
