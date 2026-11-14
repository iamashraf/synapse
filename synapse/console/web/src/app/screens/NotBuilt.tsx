import { EmptyState } from '@/ui';
import { messages } from '../messages';

/** Placeholder for a route whose feature has not been built yet. Each feature replaces its own route line. */
export default function NotBuilt() {
  return <EmptyState title={messages.notBuilt}>{messages.notBuiltNote}</EmptyState>;
}
