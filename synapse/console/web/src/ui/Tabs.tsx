import { Tabs as Base } from '@base-ui/react/tabs';
import { useId, useState, type ReactNode } from 'react';
import './Segmented.css';
import './Tabs.css';

export interface TabItem {
  readonly id: string;
  readonly label: string;
  readonly content: ReactNode;
}

interface TabsProps {
  /** Names the tab list for screen readers. */
  readonly label: string;
  readonly tabs: readonly TabItem[];
  readonly defaultTab?: string;
  readonly onChange?: (id: string) => void;
}

/** One Base UI tabs primitive behind both looks: arrows move and select (wrapping), Home and End jump, only the selected tab is a tab stop. */

/** Underlined tabs that own their panels. */
export function Tabs({ label, tabs, defaultTab, onChange }: TabsProps) {
  const base = useId();
  const [selected, setSelected] = useState(defaultTab ?? tabs[0]?.id);
  return (
    <Base.Root value={selected} onValueChange={(id: string) => { setSelected(id); onChange?.(id); }}>
      <Base.List className="tabs" aria-label={label} activateOnFocus>
        {tabs.map((tab) => <Base.Tab key={tab.id} value={tab.id} id={`${base}-tab-${tab.id}`}>{tab.label}</Base.Tab>)}
        <Base.Indicator className="tabs-ind" />
      </Base.List>
      {tabs.map((tab) => (
        <Base.Panel key={tab.id} value={tab.id} id={`${base}-panel-${tab.id}`}>
          {tab.id === selected && tab.content}
        </Base.Panel>
      ))}
    </Base.Root>
  );
}

/** The id of one TabBar tab, for its panel's aria-labelledby. */
export const tabId = (panelId: string, value: string) => `${panelId}-tab-${value}`;

interface TabBarProps<T extends string> {
  readonly label: string;
  readonly value: T;
  readonly options: readonly { readonly value: T; readonly label: string }[];
  readonly onChange: (value: T) => void;
  /** The one panel these tabs switch (the caller renders it): each tab points at it and has the id tabId(panelId, value). */
  readonly panelId: string;
}

/** Segmented-looking tabs over one panel the caller renders (the flow editor's View and Step panel). */
export function TabBar<T extends string>({ label, value, options, onChange, panelId }: TabBarProps<T>) {
  return (
    <Base.Root value={value} onValueChange={(next: T) => { onChange(next); }}>
      <Base.List className="seg" aria-label={label} activateOnFocus>
        {options.map((o) => <Base.Tab key={o.value} value={o.value} id={tabId(panelId, o.value)} aria-controls={panelId}>{o.label}</Base.Tab>)}
        <Base.Indicator className="tabs-ind" />
      </Base.List>
    </Base.Root>
  );
}
