import { useRef, type KeyboardEvent } from 'react';
import './Segmented.css';

/** The id of one tab, for a panel's aria-labelledby. */
export const tabId = (panelId: string, value: string) => `${panelId}-tab-${value}`;

interface TabBarProps<T extends string> {
  /** Names the tab list for screen readers. */
  readonly label: string;
  readonly value: T;
  readonly options: readonly { readonly value: T; readonly label: string }[];
  readonly onChange: (value: T) => void;
  /** The id of the tab panel these tabs switch: each tab points at it (aria-controls) and has the id `${panelId}-tab-${value}` for the panel's aria-labelledby. */
  readonly panelId: string;
}

/** Tabs that switch what a view shows: one selected, Left and Right (and Home and End) move and select. Looks like Segmented. */
export function TabBar<T extends string>({ label, value, options, onChange, panelId }: TabBarProps<T>) {
  const root = useRef<HTMLDivElement>(null);
  const onKeyDown = (event: KeyboardEvent) => {
    const at = options.findIndex((o) => o.value === value);
    const next = event.key === 'ArrowRight' ? (at + 1) % options.length : event.key === 'ArrowLeft' ? (at - 1 + options.length) % options.length : event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 : undefined;
    const target = next === undefined ? undefined : options[next];
    if (target === undefined) return;
    event.preventDefault();
    onChange(target.value);
    root.current?.querySelectorAll<HTMLElement>('[role="tab"]')[next ?? 0]?.focus();
  };
  return (
    <div className="seg" role="tablist" aria-label={label} ref={root} onKeyDown={onKeyDown}>
      {options.map((option) => (
        <button key={option.value} type="button" id={tabId(panelId, option.value)} role="tab" aria-controls={panelId} aria-selected={option.value === value} tabIndex={option.value === value ? 0 : -1} onClick={() => { onChange(option.value); }}>
          {option.label}
        </button>
      ))}
    </div>
  );
}
