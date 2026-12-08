import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError } from '@/api';
import { EmptyState, ErrorState, ForbiddenState, Grid, IdText, PageHeader, Panel, PanelErrorBoundary, Pill, SkeletonRows, formatVersion } from '@/ui';
import { messages } from './messages';
import { StudioAgents } from './StudioAgents';
import './AgentsScreen.css';

/** Read-only roster of the specialist agents the flows can hand a step to. The catalogue has no role text or model tier, so none is shown. */
export default function AgentsScreen() {
  const q = useQuery(apiQuery(endpoints.catalogue));
  const e = q.error;
  const tools = new Map((q.data?.tools ?? []).map((t) => [t.name, t]));
  let body;
  if (q.data) {
    body = q.data.agents.length === 0
      ? <EmptyState title={messages.empty.title}>{messages.empty.body}</EmptyState>
      : (
        <div className="ag-grid"><Grid min="md">
          {q.data.agents.map((a) => (
            <PanelErrorBoundary key={a.id} what={a.label}>
              <Panel title={a.label} headingLevel={3}>
                <p className="sm muted"><IdText value={a.id} label={messages.idLabel} /></p>
                <dl className="ag-facts">
                  <dt className="sm muted">{messages.prompt}</dt>
                  <dd className="mono">{a.promptVersion === null ? messages.noPrompt : formatVersion(a.promptVersion)}</dd>
                  <dt className="sm muted">{messages.tools}</dt>
                  <dd>
                    {a.tools.length === 0 ? <span className="muted">{messages.noTools}</span> : (
                      <ul className="ag-tools">
                        {a.tools.map((name) => {
                          const t = tools.get(name);
                          return <li key={name}><span>{t?.label ?? name}</span>{t?.stateChanging === true && <> <Pill tone="warning">{messages.changesState}</Pill></>}</li>;
                        })}
                      </ul>
                    )}
                  </dd>
                </dl>
              </Panel>
            </PanelErrorBoundary>
          ))}
        </Grid></div>
      );
  } else if (q.isError) {
    body = isApiError(e) && e.forbidden
      ? <ForbiddenState>{messages.forbidden}</ForbiddenState>
      : <ErrorState title={messages.error.title} onRetry={() => { void q.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>{messages.error.body}</ErrorState>;
  } else body = <SkeletonRows label={messages.loading} />;
  return (
    <div className="col g4">
      <PageHeader title={messages.title}>{messages.intro}</PageHeader>
      <PanelErrorBoundary what="the studio specialists"><StudioAgents /></PanelErrorBoundary>
      <h2 className="ag-h">{messages.builtIn}</h2>
      {body}
    </div>
  );
}
