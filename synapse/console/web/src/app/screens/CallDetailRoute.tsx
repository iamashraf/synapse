import CallDetailScreen, { type FlowViewProps } from '@/features/wall/CallDetailScreen';
import { FlowReadOnly } from '@/features/flows/canvas';

// Features may not import each other, so the app fills the wall's flow slot with the flows canvas.
const flowView = (props: FlowViewProps) => <FlowReadOnly {...props} />;

export default function CallDetailRoute() {
  return <CallDetailScreen flowView={flowView} />;
}
