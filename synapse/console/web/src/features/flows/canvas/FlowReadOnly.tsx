import { useQuery, type UseQueryResult } from '@tanstack/react-query';
import { useState, type ReactNode } from 'react';
import { apiQuery, endpoints, isApiError, type FlowVersion } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { ErrorState, ForbiddenNotice, PanelErrorBoundary, SkeletonRows } from '@/ui';
import { messages } from '../messages';
import { FlowCanvas, type CanvasSelection } from './FlowCanvas';
import type { PathStep } from './model';

interface FlowReadOnlyProps {
  readonly flow: string;
  readonly version: string;
  /** 'studio': a console-built flow, read through the studio's version route (it has no layout). */
  readonly source?: 'flows' | 'studio';
  readonly currentStep: string | null;
  readonly path: readonly PathStep[];
  /** 'tall' (36rem, the default) or 'compact' (22rem) for a panel beside other content. */
  readonly size?: 'compact' | 'tall';
}

const none: CanvasSelection = { kind: null, id: null };

/** One flow version, read only: for the call detail panel and the editor page. */
export function FlowReadOnly(props: FlowReadOnlyProps) {
  return (
    <PanelErrorBoundary what="the flow canvas">
      <Loaded {...props} />
    </PanelErrorBoundary>
  );
}

/** Loads one flow version and shows the loading, forbidden and error states; `children` gets the data. */
export function VersionData({ flow, version, gone, children }: { readonly flow: string; readonly version: string; readonly gone?: ReactNode; readonly children: (data: FlowVersion) => ReactNode }) {
  const query = useQuery({ ...apiQuery(endpoints.flowVersion, { params: { name: flow, version } }), staleTime: Infinity });
  return <Shown query={query} gone={gone}>{children}</Shown>;
}

/** A studio flow version: only the graph is drawn, laid out by the canvas. */
function StudioVersionData({ flow, version, gone, children }: { readonly flow: string; readonly version: string; readonly gone?: ReactNode; readonly children: (data: Pick<FlowVersion, 'graph' | 'layout'>) => ReactNode }) {
  const query = useQuery(apiQuery(endpoints.studioFlowVersion, { params: { name: flow, version } }));
  return <Shown query={query} what="studio.read" gone={gone}>{(data) => (data.graph === null ? <ErrorState title={messages.editor.error.title}>{messages.editor.error.body}</ErrorState> : children({ graph: data.graph, layout: null }))}</Shown>;
}

function Shown<T>({ query, what = 'flows.read', gone, children }: { readonly query: UseQueryResult<T>; readonly what?: 'flows.read' | 'studio.read'; readonly gone?: ReactNode; readonly children: (data: T) => ReactNode }) {
  if (query.data) return children(query.data);
  if (query.isError) {
    const error = query.error;
    if (isApiError(error) && error.forbidden) return <FlowForbidden what={what} />;
    // A retry cannot bring back a version that was deleted: show the caller's fallback instead.
    if (isApiError(error) && error.status === 404 && gone !== undefined) return <>{gone}</>;
    return (
      <ErrorState
        title={messages.editor.error.title}
        onRetry={() => { void query.refetch(); }}
        reference={isApiError(error) ? error.ref : undefined}
      >
        {messages.editor.error.body}
      </ErrorState>
    );
  }
  return <SkeletonRows label={messages.editor.loading} />;
}

/** Its own component so the session is read only when this shows. */
function FlowForbidden({ what }: { readonly what: 'flows.read' | 'studio.read' }) {
  const me = useMe();
  return <ForbiddenNotice what={messages.editor.forbiddenWhat} needed={rolesFor(what)} yours={roleName(me.roles)} />;
}

/** The call's own steps, in the order first reached, for a flow version the studio no longer has. */
function StepsFallback({ path, currentStep }: { readonly path: readonly PathStep[]; readonly currentStep: string | null }) {
  return (
    <>
      <p className="xs muted">{messages.editor.gone.title}</p>
      <ol className="detail-list" aria-label={messages.editor.gone.stepsLabel}>
        {[...new Set(path.map((p) => p.step))].map((step) => (
          <li key={step} aria-current={step === currentStep ? 'step' : undefined} className="mono">{step}</li>
        ))}
      </ol>
    </>
  );
}

function Loaded({ flow, version, source = 'flows', currentStep, path, size = 'tall' }: FlowReadOnlyProps) {
  // The catalogue only names the steps. Without it the canvas shows step ids.
  const catalogue = useQuery(apiQuery(endpoints.catalogue)).data;
  const [selection, setSelection] = useState<CanvasSelection>(none);
  const Data = source === 'studio' ? StudioVersionData : VersionData;
  return (
    <Data flow={flow} version={version} gone={<StepsFallback path={path} currentStep={currentStep} />}>
      {(data) => (
        <div className={`flows-canvas-frame${size === 'compact' ? ' is-compact' : ''}`}>
        <FlowCanvas
          graph={data.graph}
          layout={data.layout}
          catalogue={catalogue}
          readOnly
          selection={selection}
          onSelect={setSelection}
          current={currentStep ?? undefined}
          path={path}
        />
        </div>
      )}
    </Data>
  );
}
