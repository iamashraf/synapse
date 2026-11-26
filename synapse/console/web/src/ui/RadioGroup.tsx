import { Radio } from '@base-ui/react/radio';
import { RadioGroup as Base } from '@base-ui/react/radio-group';
import './Segmented.css';

interface RadioGroupProps<T extends string> {
  /** The id of the visible label that names the group. */
  readonly labelledBy: string;
  /** null: nothing chosen yet (the first option is then the tab stop). */
  readonly value: T | null;
  readonly options: readonly { readonly value: T; readonly label: string }[];
  readonly onChange: (value: T) => void;
  readonly className?: string;
}

/** A segmented-looking radio group (ADR 0084): one tab stop, arrows move and check, wrapping. */
export function RadioGroup<T extends string>({ labelledBy, value, options, onChange, className }: RadioGroupProps<T>) {
  return (
    <Base className={className === undefined ? 'seg' : `seg ${className}`} aria-labelledby={labelledBy} value={value} onValueChange={(next) => { const hit = options.find((o) => o.value === next); if (hit) onChange(hit.value); }}>
      {options.map((o) => <Radio.Root key={o.value} value={o.value} nativeButton render={<button type="button" />}>{o.label}</Radio.Root>)}
    </Base>
  );
}
