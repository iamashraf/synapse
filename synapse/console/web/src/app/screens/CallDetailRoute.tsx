import { CallCostPanel } from '@/features/cost/CallCostPanel';
import CallDetailScreen, { type FlowViewProps } from '@/features/wall/CallDetailScreen';
import { FlowReadOnly } from '@/features/flows/canvas';

// Features may not import each other, so the app fills the wall's flow and cost slots.
const flowView = (props: FlowViewProps) => <FlowReadOnly {...props} />;
const costPanel = (callId: string) => <CallCostPanel callId={callId} />;

export default function CallDetailRoute() {
  return <CallDetailScreen flowView={flowView} costPanel={costPanel} />;
}
