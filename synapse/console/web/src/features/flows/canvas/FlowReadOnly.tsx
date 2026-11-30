import { useQuery } from '@tanstack/react-query';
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
export function VersionData({ flow, version, children }: { readonly flow: string; readonly version: string; readonly children: (data: FlowVersion) => ReactNode }) {
  const query = useQuery(apiQuery(endpoints.flowVersion, { params: { name: flow, version } }));
  if (query.data) return children(query.data);
  if (query.isError) {
    const error = query.error;
    if (isApiError(error) && error.forbidden) return <FlowForbidden />;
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
function FlowForbidden() {
  const me = useMe();
  return <ForbiddenNotice what={messages.editor.forbiddenWhat} needed={rolesFor('flows.read')} yours={roleName(me.roles)} />;
}

function Loaded({ flow, version, currentStep, path, size = 'tall' }: FlowReadOnlyProps) {
  // The catalogue only names the steps. Without it the canvas shows step ids.
  const catalogue = useQuery(apiQuery(endpoints.catalogue)).data;
  const [selection, setSelection] = useState<CanvasSelection>(none);
  return (
    <VersionData flow={flow} version={version}>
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
    </VersionData>
  );
}
