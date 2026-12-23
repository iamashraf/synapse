import type { ReactNode } from 'react';
import './Segmented.css';

interface SegmentedProps<T extends string> {
  /** Names the group for screen readers. */
  readonly label: string;
  readonly value: T;
  /** A disabled option stays focusable and names its reason through `describedBy` (the id of visible text). */
  readonly options: readonly { readonly value: T; readonly label: string; readonly mark?: ReactNode; readonly disabled?: boolean; readonly describedBy?: string }[];
  readonly onChange: (value: T) => void;
}

/** Two to four options, one pressed. For view modes and density, not for navigation. */
export function Segmented<T extends string>({ label, value, options, onChange }: SegmentedProps<T>) {
  return (
    <div className="seg" role="group" aria-label={label}>
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={option.value === value}
          {...(option.disabled === true ? { 'aria-disabled': true } : {})}
          {...(option.describedBy === undefined ? {} : { 'aria-describedby': option.describedBy })}
          onClick={() => {
            if (option.disabled !== true) onChange(option.value);
          }}
        >
          {option.mark}
          {option.label}
        </button>
      ))}
    </div>
  );
}
