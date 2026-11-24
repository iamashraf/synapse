import { useState } from 'react';
import { IconButton, Input } from '@/ui';
import { messages } from '../messages';

const m = messages.editor.inspector;

/** A list of short strings: each is a chip with a remove button; Enter or a comma adds the typed text. */
export function ChipsField({ label, value, disabled, onChange }: { readonly label: string; readonly value: readonly string[]; readonly disabled: boolean; readonly onChange: (next: readonly string[]) => void }) {
  const [text, setText] = useState('');
  const add = () => {
    const chip = text.trim();
    setText('');
    if (chip !== '' && !value.includes(chip)) onChange([...value, chip]);
  };
  return (
    <div className="flows-chips">
      {value.map((chip) => (
        <span key={chip} className="flows-chip">
          {chip}
          {!disabled && <IconButton icon="x" label={m.removeChip(chip)} onClick={() => { onChange(value.filter((c) => c !== chip)); }} />}
        </span>
      ))}
      <Input
        aria-label={label}
        disabled={disabled}
        placeholder={m.addChip}
        value={text}
        onChange={(event) => { setText(event.target.value); }}
        onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ',') { event.preventDefault(); add(); } }}
        onBlur={add}
      />
    </div>
  );
}
