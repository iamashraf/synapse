import { isApiError } from '@/api';
import { EmptyState, ErrorState, ForbiddenState, Panel, SkeletonRows } from '@/ui';
import { CostTable, usd } from './CostTable';
import { useCallCost } from './queries';

/** Cost of one call by role: tokens and USD only, never call text. Shown on the call detail (calls.watch). */
export function CallCostPanel({ callId }: { readonly callId: string }) {
  const q = useCallCost(callId);
  const e = q.error;
  return (
    <Panel title="LLM cost">
      {q.data ? (
        q.data.roles.length === 0 ? (
          <EmptyState title="No cost recorded yet">Cost is written when the call ends.</EmptyState>
        ) : (
          <>
            <CostTable label="Cost by role" roles={q.data.roles} />
            <p className="sm" data-testid="cost-total">
              Total: {usd(q.data.totalUsd)}
              {q.data.unpriced && ' (a model has no price, so no total)'}
            </p>
          </>
        )
      ) : q.isError ? (
        isApiError(e) && e.forbidden ? (
          <ForbiddenState>Cost is visible to supervisors.</ForbiddenState>
        ) : (
          <ErrorState title="Cost is not available" onRetry={() => { void q.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>
            The cost data could not be read. The call itself is not affected.
          </ErrorState>
        )
      ) : (
        <SkeletonRows label="Loading cost" />
      )}
    </Panel>
  );
}
