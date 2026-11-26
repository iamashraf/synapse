import { Menu } from '@/ui';
import { messages } from '../messages';

const m = messages.editor.inspector;

export interface MenuProps { readonly isStart: boolean; readonly why: string | undefined; readonly onStart: () => void; readonly onDelete: () => void }

/** "Step actions": Make start step and Delete step. A blocked item stays focusable and says why (ui/Menu). */
export function StepMenu({ isStart, why, onStart, onDelete }: MenuProps) {
  return (
    <Menu
      label={m.stepActions}
      items={[
        { label: m.makeStart, onSelect: onStart, blocked: why ?? (isStart ? m.isStart : undefined) },
        { label: m.deleteStep, onSelect: onDelete, blocked: why ?? (isStart ? m.deleteStartReason : undefined), danger: true },
      ]}
    />
  );
}
