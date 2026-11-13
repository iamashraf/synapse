import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { apiQuery, endpoints, isApiError } from '@/api';
import { useMe } from '@/auth';
import { ErrorState, ForbiddenState, PanelErrorBoundary, SkeletonRows } from '@/ui';
import { messages } from '../messages';
import { FlowCanvas, type CanvasSelection } from './FlowCanvas';
import type { PathStep } from './model';

interface FlowReadOnlyProps {
  readonly flow: string;
  readonly version: string;
  readonly currentStep: string | null;
  readonly path: readonly PathStep[];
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

function Loaded({ flow, version, currentStep, path }: FlowReadOnlyProps) {
  const query = useQuery(apiQuery(endpoints.flowVersion, { params: { name: flow, version } }));
  // The catalogue only names the steps. Without it the canvas shows step ids.
  const catalogue = useQuery(apiQuery(endpoints.catalogue)).data;
  const me = useMe();
  const [selection, setSelection] = useState<CanvasSelection>(none);

  if (query.data) {
    return (
      <FlowCanvas
        graph={query.data.graph}
        layout={query.data.layout}
        catalogue={catalogue}
        readOnly
        selection={selection}
        onSelect={setSelection}
        current={currentStep ?? undefined}
        path={path}
      />
    );
  }
  if (query.isError) {
    const error = query.error;
    if (isApiError(error) && error.forbidden) return <ForbiddenState>{messages.editor.forbidden(me.role)}</ForbiddenState>;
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
