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
    connect: useCallback((from: string, to: string, event: string) => { dispatch({ type: 'connect', from, to, event }); }, []),
    remove: useCallback(() => { dispatch({ type: 'deleteSelection' }); }, []),
    removeEdge: useCallback((id: string, from: string) => { dispatch({ type: 'deleteEdge', id, from }); }, []),
    move: useCallback((id: string, position: Position) => { dispatch({ type: 'moveNode', id, position }); }, []),
    moveEnd: useCallback(() => { dispatch({ type: 'commitMove' }); }, []),
    updateNode: useCallback((id: string, patch: Readonly<Record<string, JsonValue>>) => { dispatch({ type: 'updateNode', id, patch }); }, []),
    updateEdge: useCallback((id: string, patch: EdgePatch) => { dispatch({ type: 'updateEdge', id, patch }); }, []),
    setStart: useCallback((id: string) => { dispatch({ type: 'setStart', id }); }, []),
    editGraph: useCallback((graph: FlowGraph, notice: string | null) => { dispatch({ type: 'editGraph', graph, notice }); }, []),
    tidy: useCallback((layout: Layout) => { dispatch({ type: 'tidy', layout }); }, []),
    duplicate: useCallback(() => { dispatch({ type: 'duplicateSelection' }); }, []),
    undo: useCallback(() => { dispatch({ type: 'undo' }); }, []),
    /** Replaces the graph, layout and baseline (new `key`) and clears undo and the selection. */
    reset: useCallback((graph: FlowGraph, layout: FlowLayout, key: string) => { dispatch({ type: 'reset', graph, layout, key }); }, []),
    redo: useCallback(() => { dispatch({ type: 'redo' }); }, []),
  };
}
