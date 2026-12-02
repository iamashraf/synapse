import type { ReactNode } from 'react';
import { useQueryClient, type UseQueryResult } from '@tanstack/react-query';
import { apiQuery, endpoints, request, type Catalogue, type FlowGraph, type FlowLayout, type FlowVersion } from '@/api';
import { VersionData } from '../canvas';
import { useCatalogue } from '../queries';
import { useValidation } from './useValidation';

/** What a save sends: the edited graph and positions, and the version it was made from. */
export interface SaveRequest {
  readonly flow: string;
  readonly graph: FlowGraph;
  readonly layout: NonNullable<FlowLayout>;
  readonly base: { readonly version: string; readonly sha256: string };
}

/**
 * Where the editor reads and writes. `load` is a component that renders its own loading and error states.
 * `useSave`, `useCatalogue` and `useValidation` are hooks the Editor calls on every render, so each must keep the same identity.
 * `save` rejects with the error the Editor turns into a problem strip (see `saveProblem`).
 */
export interface EditorSource {
  readonly load: (props: { readonly flow: string; readonly version: string; readonly children: (data: FlowVersion) => ReactNode }) => ReactNode;
  /** The host shows its own conflict strip for a stale save (the studio draft's revision), so the editor adds none and does not look for a newer flows/ version. */
  readonly hostConflict?: boolean;
  readonly useSave: () => (request: SaveRequest) => Promise<{ readonly version: string }>;
  readonly useCatalogue: () => UseQueryResult<Catalogue>;
  readonly useValidation: (graph: FlowGraph, enabled: boolean) => ReturnType<typeof useValidation>;
}

function useFlowsSave() {
  const queryClient = useQueryClient();
  return async ({ flow, graph, layout, base }: SaveRequest) => {
    const ack = await request(endpoints.createDraft, { params: { name: flow }, body: { graph, layout, base } });
    // The version list must know the new version before the screen opens it.
    await queryClient.invalidateQueries({ queryKey: apiQuery(endpoints.flows).queryKey });
    return ack;
  };
}

/** The flows/ store behind `/flows/:name`. */
export const flowsSource: EditorSource = { load: VersionData, useSave: useFlowsSave, useCatalogue, useValidation };
