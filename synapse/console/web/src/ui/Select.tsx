import { Select as Base } from '@base-ui/react/select';
import type { Ref } from 'react';
import { Icon } from './Icon';
import { POSITIONER, usePopupContainer } from './popupLayer';
import './Popup.css';
import './Select.css';

export interface SelectOption {
  readonly value: string;
  readonly label: string;
  readonly disabled?: boolean;
}

interface SelectProps {
  readonly options: readonly SelectOption[];
  readonly value: string;
  readonly onValueChange: (value: string) => void;
  readonly id?: string;
  readonly 'aria-label'?: string;
  readonly 'aria-describedby'?: string | undefined;
  readonly 'aria-invalid'?: true | undefined;
  /** Locked (read-only): a focusable trigger that says why through aria-describedby. The list never mounts. */
  readonly 'aria-disabled'?: true;
  /** Not focusable at all. Prefer a lock with a reason. */
  readonly disabled?: boolean;
  readonly ref?: Ref<HTMLButtonElement>;
}

/** A select-only combobox (ARIA 1.2) on the shared popup surface. Takes a Field's control props, like Input. */
export function Select({ options, value, onValueChange, disabled = false, ref, ...aria }: SelectProps) {
  const container = usePopupContainer();
  // Nothing to choose: the trigger says so and stays locked instead of opening an empty list.
  const empty = options.length === 0;
  const label = empty ? 'None available' : options.find((o) => o.value === value)?.label ?? value;
  if (aria['aria-disabled'] === true || empty) {
    return (
      <button type="button" role="combobox" aria-expanded="false" className="in sel" ref={ref} {...aria} aria-disabled="true">
        <span className="sel-val">{label}</span>
        <Icon name="lock" />
      </button>
    );
  }
  return (
    <Base.Root
      items={options}
      value={value}
      disabled={disabled}
      onValueChange={(next) => { if (typeof next === 'string') onValueChange(next); }}
    >
      <Base.Trigger className="in sel" ref={ref} {...aria}>
        <Base.Value className="sel-val">{() => label}</Base.Value>
        <Base.Icon className="sel-icon"><Icon name="chevron-down" /></Base.Icon>
      </Base.Trigger>
      <Base.Portal {...(container ? { container } : {})}>
        <Base.Positioner {...POSITIONER} alignItemWithTrigger={false}>
          <Base.Popup className="pop">
            <Base.List>
              {options.map((o) => (
                <Base.Item key={o.value} value={o.value} disabled={o.disabled === true} className="item" data-value={o.value}>
                  <Base.ItemIndicator className="item-check" keepMounted><Icon name="check" /></Base.ItemIndicator>
                  <Base.ItemText className="item-label">{o.label}</Base.ItemText>
                </Base.Item>
              ))}
            </Base.List>
          </Base.Popup>
        </Base.Positioner>
      </Base.Portal>
    </Base.Root>
  );
}
