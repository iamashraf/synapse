import { useCallback, useEffect, useState } from 'react';
import { endpoints, request, type FlowGraph, type FlowIssue } from '@/api';

export const VALIDATE_DEBOUNCE_MS = 500;

/** The route a graph is checked against: the flows/ store's, or the studio's. */
type Check = typeof endpoints.validateFlow | typeof endpoints.studioFlowCheck;

interface Checked {
  readonly issues: readonly FlowIssue[];
  /** The graph `issues` belong to. Issues of an older graph are shown but never block a save. */
  readonly graph: FlowGraph | undefined;
  /** The graph whose check failed (network, 503). */
  readonly failed: FlowGraph | undefined;
  /** Mermaid text of the compiled graph of `graph`, when the server sent one. */
  readonly picture?: string | undefined;
}

/**
 * Validates the draft after edits stop (debounced). A newer edit aborts the request in flight and its
 * answer is dropped, so a slow answer for an old graph can never replace a newer one.
 */
export function useValidation(graph: FlowGraph, enabled: boolean, check: Check = endpoints.validateFlow) {
  const [checked, setChecked] = useState<Checked>({ issues: [], graph: undefined, failed: undefined });
  useEffect(() => {
    if (!enabled) return undefined;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      request(check, { body: { graph }, signal: controller.signal }).then(
        (result) => { if (!controller.signal.aborted) setChecked({ issues: result.issues, graph, failed: undefined, picture: result.picture }); },
        () => { if (!controller.signal.aborted) setChecked((c) => ({ ...c, failed: graph })); },
      );
    }, VALIDATE_DEBOUNCE_MS);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [graph, enabled, check]);
  /** Shows the issues of a refused save as the current ones. */
  const report = useCallback((forGraph: FlowGraph, issues: readonly FlowIssue[]) => { setChecked({ issues, graph: forGraph, failed: undefined }); }, []);
  const status = checked.failed === graph ? 'failed' : checked.graph === graph ? 'done' : 'checking';
  return { status, issues: checked.issues, current: status === 'done', report, picture: status === 'done' ? checked.picture : undefined };
}
