import { useRef, useState } from 'react';
import { IconButton, Input } from '@/ui';
import { messages } from '../messages';

const m = messages.editor.inspector;

/** A list of short strings: each is a chip with a remove button; Enter or a comma adds the typed text. */
export function ChipsField({ label, value, disabled, describedBy, invalid, onChange }: { readonly label: string; readonly value: readonly string[]; readonly disabled: boolean; readonly describedBy?: string | undefined; readonly invalid?: boolean; readonly onChange: (next: readonly string[]) => void }) {
  const [text, setText] = useState('');
  const root = useRef<HTMLDivElement>(null);
  const add = () => {
    if (disabled) return;
    const chip = text.trim();
    setText('');
    if (chip !== '' && !value.includes(chip)) onChange([...value, chip]);
  };
  return (
    <div className="flows-chips" ref={root}>
      {value.map((chip) => (
        <span key={chip} className="flows-chip">
          {chip}
          {!disabled && <IconButton icon="x" label={m.removeChip(chip)} onClick={() => { onChange(value.filter((c) => c !== chip)); }} />}
        </span>
      ))}
      <Input
        aria-label={label}
        readOnly={disabled}
        aria-disabled={disabled || undefined}
        aria-describedby={describedBy}
        aria-invalid={invalid === true ? true : undefined}
        placeholder={m.addChip}
        value={text}
        onChange={(event) => { setText(event.target.value); }}
        onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ',') { event.preventDefault(); add(); } }}
        onBlur={(event) => { if (!root.current?.contains(event.relatedTarget)) add(); }}
      />
    </div>
  );
}
