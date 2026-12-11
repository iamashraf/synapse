import { useCan } from '@/auth';
import { CallActionsPanel } from '@/features/actions/CallActionsPanel';
import { CallRefusalsPanel } from '@/features/actions/CallRefusalsPanel';
import { CorrectionPanel } from '@/features/approvals/CorrectionPanel';
import { CallCostPanel } from '@/features/cost/CallCostPanel';
import CallDetailScreen, { type FlowViewProps } from '@/features/wall/CallDetailScreen';
import { ExplainPanel } from '@/features/wall/ExplainPanel';
import { TurnsPanel } from '@/features/wall/TurnsPanel';
import { MonitorPanel } from '@/features/monitor/MonitorPanel';
import { TakeOverPanel } from '@/features/monitor/TakeOverPanel';
import { EndCallPanel } from '@/features/monitor/EndCallControl';
import { FlowReadOnly } from '@/features/flows/canvas';
import { CallPromptsLine } from '@/features/prompts/CallPromptsLine';

// Features may not import each other, so the app fills the wall's flow and cost slots.
const flowView = (props: FlowViewProps) => <FlowReadOnly {...props} />;
// The route already needs calls.watch; this also hides the panel (and its request) from a session without it.
export function CostSlot({ callId }: { readonly callId: string }) {
  return useCan()('calls.watch') ? <CallCostPanel callId={callId} /> : null;
}
const costPanel = (callId: string) => <CostSlot callId={callId} />;

export function ActionsSlot({ callId, live }: { readonly callId: string; readonly live: boolean }) {
  return useCan()('calls.watch') ? <><CallActionsPanel callId={callId} live={live} /><CallRefusalsPanel callId={callId} live={live} /><TurnsPanel callId={callId} live={live} /><ExplainPanel callId={callId} live={live} /></> : null;
}
const actionsPanel = (callId: string, live: boolean) => <ActionsSlot callId={callId} live={live} />;

export function MonitorSlot({ callId, ended }: { readonly callId: string; readonly ended: boolean }) {
  const can = useCan();
  return (
    <>
      {can('calls.monitor') && <MonitorPanel callId={callId} ended={ended} />}
      {can('calls.take_over') && <TakeOverPanel callId={callId} ended={ended} />}
      {can('calls.end') && <EndCallPanel callId={callId} ended={ended} />}
      {can('calls.correct') && !ended && <CorrectionPanel callId={callId} />}
    </>
  );
}
const monitorPanel = (callId: string, ended: boolean) => <MonitorSlot callId={callId} ended={ended} />;

export function PromptsSlot({ callId }: { readonly callId: string }) {
  return useCan()('calls.watch') ? <CallPromptsLine callId={callId} /> : null;
}
const promptsLine = (callId: string) => <PromptsSlot callId={callId} />;

export default function CallDetailRoute() {
  return <CallDetailScreen flowView={flowView} costPanel={costPanel} actionsPanel={actionsPanel} monitorPanel={monitorPanel} promptsLine={promptsLine} />;
}
