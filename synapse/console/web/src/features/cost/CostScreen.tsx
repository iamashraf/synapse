import { useState } from 'react';
import { isApiError } from '@/api';
import { EmptyState, ErrorState, ForbiddenState, PageHeader, Panel, Segmented, SkeletonRows } from '@/ui';
import { CostChart } from './CostChart';
import { CostTable, usd } from './CostTable';
import { PERIODS, useCostOverview, type Period } from './queries';
import './CostChart.css';

const options = PERIODS.map((d) => ({ value: String(d), label: d === 1 ? 'Last day' : `Last ${String(d)} days` }));

/** Admin overview: LLM cost per role for a period. Tokens and USD only. */
export default function CostScreen() {
  const [days, setDays] = useState<Period>(7);
  const q = useCostOverview(days);
  const e = q.error;
  return (
    <div className="col g4">
      <PageHeader title="LLM cost" actions={<Segmented label="Period" value={String(days)} options={options} onChange={(v) => { setDays(Number(v) as Period); }} />}>
        Tokens and USD per role, from the price table. A model with no price shows unpriced.
      </PageHeader>
      {q.data && q.data.byDay.length > 0 && (
        <Panel title="Cost per day" headingLevel={2}>
          <CostChart days={q.data.byDay} label="Cost per day, USD" />
          <p className="sm muted">Cost per day, USD. A day with no priced usage shows unpriced.</p>
        </Panel>
      )}
      <Panel title="By role" headingLevel={2}>
        {q.data ? (
          q.data.roles.length === 0 ? (
            <EmptyState title="No cost recorded">No call finished in this period.</EmptyState>
          ) : (
            <>
              <CostTable label="Cost by role" roles={q.data.roles} showCalls showHitRate />
              <p className="sm" data-testid="cost-total">Total: {usd(q.data.totalUsd)}{q.data.unpriced && ' (a model has no price, so no total)'}</p>
            </>
          )
        ) : q.isError ? (
          isApiError(e) && e.forbidden ? (
            <ForbiddenState>The cost overview is for administrators.</ForbiddenState>
          ) : (
            <ErrorState title="Cost is not available" onRetry={() => { void q.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>
              {isApiError(e) && e.code === 'not_configured' ? 'Cost data is not configured on this server.' : 'The cost data could not be read.'}
            </ErrorState>
          )
        ) : (
          <SkeletonRows label="Loading cost" />
        )}
      </Panel>
    </div>
  );
}
