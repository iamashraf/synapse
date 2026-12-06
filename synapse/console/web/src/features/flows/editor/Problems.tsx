import type { FlowGraph, FlowIssue } from '@/api';
import { Button, Icon, UntrustedText } from '@/ui';
import { messages } from '../messages';
import type { Selection } from './state';

const m = messages.editor.problems;

/** True when the graph uses a schema-2 field (state, set, when or a call step): only the graph engine runs it. */
export const graphOnly = (graph: FlowGraph): boolean =>
  graph.state !== undefined || graph.nodes.some((n) => n.type === 'call' || n['set'] !== undefined || n['when'] !== undefined);

/**
 * Every validation problem of the flow, placed or not. A row with a step that is on the canvas has a button that selects it; the canvas pans to it.
 * `picture` is the compiled graph as Mermaid text, shown as text (no renderer is loaded).
 */
export function Problems({ issues, graph, onJump, picture }: { readonly issues: readonly FlowIssue[]; readonly graph: FlowGraph; readonly onJump: (selection: Selection) => void; readonly picture?: string | undefined }) {
  return (
    <section className="flows-problems" aria-labelledby="flows-problems-title">
      <h3 id="flows-problems-title">{m.label}</h3>
      <ul aria-label={m.label}>
        {issues.map((issue, n) => {
          const step = issue.step !== undefined && graph.nodes.some((node) => node.id === issue.step) ? issue.step : undefined;
          return (
            <li key={`${issue.code}:${String(n)}`} className={`flows-problem is-${issue.severity}`}>
              <span className="flows-problem-sev"><Icon name={issue.severity === 'error' ? 'x' : 'alert'} size="sm" /> {m.severity[issue.severity]}</span>
              <span className="flows-problem-step mono">{issue.step ?? m.wholeFlow}</span>
              <span className="flows-problem-text"><UntrustedText text={issue.message} /></span>
              {issue.path !== undefined && <span className="flows-problem-path mono"><UntrustedText text={issue.path} /></span>}
              {step !== undefined && <Button size="sm" variant="quiet" onClick={() => { onJump({ kind: 'node', id: step }); }}>{m.jump(step)}</Button>}
            </li>
          );
        })}
      </ul>
      {picture !== undefined && picture !== '' && (
        <details className="flows-picture">
          <summary>{m.picture}</summary>
          <pre className="mono"><UntrustedText text={picture} /></pre>
        </details>
      )}
    </section>
  );
}
