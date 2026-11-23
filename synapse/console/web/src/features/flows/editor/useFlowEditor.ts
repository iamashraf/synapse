import { useCallback, useReducer } from 'react';
import type { Catalogue, JsonValue, FlowGraph, FlowLayout } from '@/api';
import { initEditor, isDirty, reduce, type EdgePatch, type Layout, type Position, type Selection } from './state';

interface Source {
  readonly graph: FlowGraph;
  readonly layout: FlowLayout;
  readonly key: string;
}

/** The reducer with typed action creators. The catalogue only supplies step types and fixed events. */
export function useFlowEditor(source: Source, catalogue: Catalogue | undefined) {
  const [state, dispatch] = useReducer(reduce, source, (s) => initEditor(s.graph, s.layout, s.key));
  const { graph } = state;
  return {
    state,
    dirty: isDirty(state),
    canUndo: state.past.length > 0,
    canRedo: state.future.length > 0,
    select: useCallback((selection: Selection) => { dispatch({ type: 'select', selection }); }, []),
    addStep: useCallback(
      (typeName: string, position?: Position) => {
        dispatch({ type: 'addStep', typeName, stepType: catalogue?.stepTypes.find((t) => t.type === typeName), ...(position ? { position } : {}) });
      },
      [catalogue],
    ),
    connect: useCallback(
      (from: string, to: string, event?: string) => {
        const type = graph.nodes.find((n) => n.id === from)?.type;
        dispatch({ type: 'connect', from, to, fixedEvents: catalogue?.stepTypes.find((t) => t.type === type)?.events.fixed ?? [], ...(event === undefined ? {} : { event }) });
      },
      [catalogue, graph],
    ),
    remove: useCallback(() => { dispatch({ type: 'deleteSelection' }); }, []),
    move: useCallback((id: string, position: Position) => { dispatch({ type: 'moveNode', id, position }); }, []),
    moveEnd: useCallback(() => { dispatch({ type: 'commitMove' }); }, []),
    updateNode: useCallback((id: string, patch: Readonly<Record<string, JsonValue>>) => { dispatch({ type: 'updateNode', id, patch }); }, []),
    updateEdge: useCallback((id: string, patch: EdgePatch) => { dispatch({ type: 'updateEdge', id, patch }); }, []),
    setStart: useCallback((id: string) => { dispatch({ type: 'setStart', id }); }, []),
    tidy: useCallback((layout: Layout) => { dispatch({ type: 'tidy', layout }); }, []),
    duplicate: useCallback(() => { dispatch({ type: 'duplicateSelection' }); }, []),
    undo: useCallback(() => { dispatch({ type: 'undo' }); }, []),
    redo: useCallback(() => { dispatch({ type: 'redo' }); }, []),
  };
}
