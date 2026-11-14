import { EmptyState } from '@/ui';
import { messages } from '../messages';

/** Tools and Policies: the specs do not describe these screens, so they say so instead of showing a guess. */
export default function NoDesign() {
  return <EmptyState title={messages.noDesign}>{messages.noDesignNote}</EmptyState>;
}
