import { useQuery } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { apiQuery, endpoints, isApiError, type FlowEdge, type FlowNode } from '@/api';
import { ErrorState, Panel, SkeletonRows, UntrustedText, formatVersion, stepTypeLabel } from '@/ui';
import { diffGraphs, isSame } from '../diff';
import { messages } from '../messages';

const m = messages.diff;

const List = ({ title, children }: { readonly title: string; readonly children: ReactNode }) => (
  <>
    <h4>{title}</h4>
    <ul>{children}</ul>
  </>
);
const step = (n: FlowNode) => <li key={n.id}><UntrustedText text={m.step(n.id, stepTypeLabel(n.type))} /></li>;
const edge = (e: FlowEdge) => <li key={`${e.from}|${e.event}|${e.to}|${e.line ?? ''}`}><UntrustedText text={m.edge(e.from, e.event, e.to)} /></li>;

/** A read-only comparison of two versions of one flow: what was added, removed and changed from `from` to `to`. */
export function VersionDiff({ flow, from, to }: { readonly flow: string; readonly from: string; readonly to: string }) {
  const a = useQuery(apiQuery(endpoints.flowVersion, { params: { name: flow, version: from } }));
  const b = useQuery(apiQuery(endpoints.flowVersion, { params: { name: flow, version: to } }));
  const title = m.title(formatVersion(from), formatVersion(to));
  if (a.data === undefined || b.data === undefined) {
    const error = a.error ?? b.error;
    if (a.isError || b.isError) {
      return (
        <ErrorState title={m.error.title} onRetry={() => { void a.refetch(); void b.refetch(); }} reference={isApiError(error) ? error.ref : undefined}>
          {m.error.body}
        </ErrorState>
      );
    }
    return <SkeletonRows label={m.loading} />;
  }
  const d = diffGraphs(a.data.graph, b.data.graph);
  return (
    <Panel title={title}>
      {isSame(d) ? (
        <p>{m.same}</p>
      ) : (
        <>
          {d.start !== null && <p><UntrustedText text={m.start(d.start.from, d.start.to)} /></p>}
          {d.description && <p>{m.description}</p>}
          {d.added.length > 0 && <List title={m.added}>{d.added.map(step)}</List>}
          {d.removed.length > 0 && <List title={m.removed}>{d.removed.map(step)}</List>}
          {d.changed.length > 0 && (
            <List title={m.changed}>
              {d.changed.map((c) => (
                <li key={c.id}>
                  <UntrustedText text={m.step(c.id, stepTypeLabel(c.type))} />
                  <ul>
                    {c.fields.map((f) => (
                      <li key={f.name}>
                        <UntrustedText text={f.name} />: {m.from} <UntrustedText text={f.from === '' ? m.empty : f.from} />, {m.to} <UntrustedText text={f.to === '' ? m.empty : f.to} />
                      </li>
                    ))}
                  </ul>
                </li>
              ))}
            </List>
          )}
          {d.edgesAdded.length > 0 && <List title={m.edgesAdded}>{d.edgesAdded.map(edge)}</List>}
          {d.edgesRemoved.length > 0 && <List title={m.edgesRemoved}>{d.edgesRemoved.map(edge)}</List>}
        </>
      )}
    </Panel>
  );
}
