import type { FlowGraph, FlowIssue } from '@/api';
import { Button, Icon, UntrustedText } from '@/ui';
import { messages } from '../messages';
import { issueSentence, locate, pathWords } from './issueText';
import type { Selection } from './state';
import './FlowState.css';

export { graphOnly } from './flowState';

const m = messages.editor.problems;

/**
 * Every validation problem of the flow, placed or not, in plain words. A row whose path names a field has Go to field;
 * one that names only a step on the canvas has a button that selects it. `picture` is the compiled graph as Mermaid text
 * (no renderer is loaded).
 */
export function Problems({ issues, graph, onJump, onGoTo, picture }: { readonly issues: readonly FlowIssue[]; readonly graph: FlowGraph; readonly onJump: (selection: Selection) => void; readonly onGoTo?: (path: string) => void; readonly picture?: string | undefined }) {
  return (
    <section className="flows-problems" aria-labelledby="flows-problems-title">
      <h3 id="flows-problems-title">{m.label}</h3>
      <ul aria-label={m.label}>
        {issues.map((issue, n) => {
          const step = issue.step !== undefined && graph.nodes.some((node) => node.id === issue.step) ? issue.step : undefined;
          const target = locate(issue.path);
          const reachable = target !== null && (target.kind === 'state' || graph.nodes.some((node) => node.id === target.step));
          const words = issue.path === undefined ? [] : pathWords(issue.path);
          return (
            <li key={`${issue.code}:${String(n)}`} className={`flows-problem is-${issue.severity}`}>
              <span className="flows-problem-sev"><Icon name={issue.severity === 'error' ? 'x' : 'alert'} size="sm" /> {m.severity[issue.severity]}</span>
              <span className="flows-problem-step mono">{issue.step ?? m.wholeFlow}</span>
              <span className="flows-problem-text"><UntrustedText text={issueSentence(issue, graph)} /></span>
              {issue.path !== undefined && (
                <span className="gp-path flows-problem-path">
                  {words.length > 0 && <span>{words.join(', ')}</span>}
                  <code className="mono"><UntrustedText text={issue.path} /></code>
                </span>
              )}
              {reachable && onGoTo && issue.path !== undefined
                ? <Button size="sm" variant="quiet" onClick={() => { onGoTo(issue.path ?? ''); }}>{m.goToField}</Button>
                : step !== undefined && <Button size="sm" variant="quiet" onClick={() => { onJump({ kind: 'node', id: step }); }}>{m.jump(step)}</Button>}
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
