import { useCallback, useEffect, useState } from 'react';
import { endpoints, request, type FlowGraph, type FlowIssue } from '@/api';

export const VALIDATE_DEBOUNCE_MS = 500;

interface Checked {
  readonly status: 'checking' | 'done' | 'failed';
  readonly issues: readonly FlowIssue[];
  /** The graph `issues` belong to. Issues of an older graph are shown but never block a save. */
  readonly graph: FlowGraph | undefined;
}

/**
 * Validates the draft after edits stop (debounced). A newer edit aborts the request in flight and its
 * answer is dropped, so a slow answer for an old graph can never replace a newer one.
 */
export function useValidation(graph: FlowGraph, enabled: boolean) {
  const [checked, setChecked] = useState<Checked>({ status: 'checking', issues: [], graph: undefined });
  useEffect(() => {
    if (!enabled) return undefined;
    setChecked((c) => ({ ...c, status: 'checking' }));
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      request(endpoints.validateFlow, { body: { graph }, signal: controller.signal }).then(
        (result) => { if (!controller.signal.aborted) setChecked({ status: 'done', issues: result.issues, graph }); },
        () => { if (!controller.signal.aborted) setChecked((c) => ({ ...c, status: 'failed' })); },
      );
    }, VALIDATE_DEBOUNCE_MS);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [graph, enabled]);
  /** Shows the issues of a refused save as the current ones. */
  const report = useCallback((forGraph: FlowGraph, issues: readonly FlowIssue[]) => { setChecked({ status: 'done', issues, graph: forGraph }); }, []);
  return { status: checked.status, issues: checked.issues, current: checked.graph === graph && checked.status === 'done', report };
}
