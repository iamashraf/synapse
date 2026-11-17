import { Segmented } from '@/ui';
import { messages as m } from './messages';

export type DeskPresence = 'ready' | 'not_ready' | 'offline';

interface PresenceToggleProps {
  readonly value: DeskPresence;
  readonly onChange: (next: DeskPresence) => void;
}

/** Ready, Away or Offline. The server names Away "not_ready". */
export function PresenceToggle({ value, onChange }: PresenceToggleProps) {
  return (
    <Segmented
      label={m.presence.label}
      value={value}
      onChange={onChange}
      options={[
        { value: 'ready', label: m.presence.ready },
        { value: 'not_ready', label: m.presence.not_ready },
        { value: 'offline', label: m.presence.offline },
      ]}
    />
  );
}
