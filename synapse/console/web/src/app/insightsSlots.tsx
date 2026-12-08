import { lazy, Suspense } from 'react';
import { SkeletonRows, type Slots } from '@/ui';

// Loaded on first use, so the app shell does not carry the insights code or its fixture layer.
const AgentInsights = lazy(() => import('@/features/insights/AgentInsights').then((m) => ({ default: m.AgentInsights })));
const FlowReadOnly = lazy(() => import('@/features/flows/canvas').then((m) => ({ default: m.FlowReadOnly })));
const NeedsAttention = lazy(() => import('@/features/insights/NeedsAttention').then((m) => ({ default: m.NeedsAttention })));

export const insightsSlots: Slots = {
  agentInsights: (agent) => <Suspense fallback={<SkeletonRows label="Loading how this agent is doing" />}><AgentInsights key={agent} agent={agent} /></Suspense>,
  studioFlow: (flow, version) => <Suspense fallback={<SkeletonRows label="Loading the flow" />}><FlowReadOnly key={version} flow={flow} version={version} source="studio" currentStep={null} path={[]} size="compact" /></Suspense>,
  needsAttention: <Suspense fallback={<SkeletonRows label="Loading what needs attention" />}><NeedsAttention /></Suspense>,
};
