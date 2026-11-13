import { useId, type ComponentProps, type ReactNode } from 'react';
import { Icon } from './Icon';
import './Field.css';

/** What a control needs from its Field so the label, hint and error are announced. */
export interface FieldControlProps {
  readonly id: string;
  readonly 'aria-describedby': string | undefined;
  readonly 'aria-invalid': true | undefined;
}

interface FieldProps {
  readonly label: ReactNode;
  readonly hint?: string;
  /** Replaces the hint. Validate on blur, not on every key. */
  readonly error?: string;
  readonly children: (control: FieldControlProps) => ReactNode;
}

export function Field({ label, hint, error, children }: FieldProps) {
  const id = useId();
  const describedBy = error !== undefined ? `${id}-error` : hint !== undefined ? `${id}-hint` : undefined;
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {children({ id, 'aria-describedby': describedBy, 'aria-invalid': error !== undefined ? true : undefined })}
      {error !== undefined ? (
        <span className="err" id={`${id}-error`}>
          <Icon name="x" /> {error}
        </span>
      ) : (
        hint !== undefined && (
          <span className="hint" id={`${id}-hint`}>
            {hint}
          </span>
        )
      )}
    </div>
  );
}

export function Input(props: Omit<ComponentProps<'input'>, 'className'>) {
  return <input {...props} className="in" />;
}

/** Native select, styled. Use it on short lists. */
export function Select(props: Omit<ComponentProps<'select'>, 'className'>) {
  return <select {...props} className="in sel" />;
}
