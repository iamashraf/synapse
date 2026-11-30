import { lazy, Suspense } from 'react';
import { SkeletonRows, type Slots } from '@/ui';

// Loaded on first use, so the app shell does not carry the insights code or its fixture layer.
const AgentInsights = lazy(() => import('@/features/insights/AgentInsights').then((m) => ({ default: m.AgentInsights })));
const NeedsAttention = lazy(() => import('@/features/insights/NeedsAttention').then((m) => ({ default: m.NeedsAttention })));

/** What the app puts in the flow editor and Home slots. */
export const insightsSlots: Slots = {
  agentInsights: (agent) => <Suspense fallback={<SkeletonRows label="Loading how this agent is doing" />}><AgentInsights key={agent} agent={agent} /></Suspense>,
  needsAttention: <Suspense fallback={<SkeletonRows label="Loading what needs attention" />}><NeedsAttention /></Suspense>,
};
