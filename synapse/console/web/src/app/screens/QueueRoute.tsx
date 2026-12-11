import { useCan } from '@/auth';
import { EndCallControl } from '@/features/monitor/EndCallControl';
import QueueScreen from '@/features/queue/QueueScreen';

// Features may not import each other, so the app gives the queue its End call control, only to a session holding calls.end.
export default function QueueRoute() {
  const canEnd = useCan()('calls.end');
  return <QueueScreen {...(canEnd ? { endCall: (callId: string, callerLabel: string) => <EndCallControl callId={callId} callerLabel={callerLabel} ended={false} size="sm" /> } : {})} />;
}
