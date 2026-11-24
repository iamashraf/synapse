import { useId, useState } from 'react';
import type { Catalogue } from '@/api';
import { Input, Pill } from '@/ui';
import { messages } from '../messages';

const m = messages.editor.inspector;

interface Props {
  readonly value: readonly string[];
  /** The tools of the chosen agent: they are listed first. */
  readonly agentTools: readonly string[];
  readonly tools: Catalogue['tools'];
  readonly max: number | undefined;
  readonly disabled: boolean;
  readonly onChange: (next: readonly string[]) => void;
}

/** A checklist of tools: the agent's own first, then the rest. A ticked tool the catalogue lacks stays ticked. */
export function ToolsField({ value, agentTools, tools, max, disabled, onChange }: Props) {
  const [full, setFull] = useState(false);
  const known = new Map(tools.map((t) => [t.name, t]));
  const mine = agentTools;
  const other = [...tools.map((t) => t.name).filter((n) => !agentTools.includes(n)), ...value.filter((n) => !known.has(n) && !agentTools.includes(n))];
  const toggle = (name: string, on: boolean) => {
    if (on && max !== undefined && value.length >= max) { setFull(true); return; }
    setFull(false);
    onChange(on ? [...value, name] : value.filter((v) => v !== name));
  };
  return (
    <>
      {mine.length > 0 && <Group title={m.toolsMine} names={mine} value={value} known={known} disabled={disabled} toggle={toggle} />}
      <Group title={m.toolsOther} names={other} value={value} known={known} disabled={disabled} toggle={toggle} />
      <span className="hint">{m.toolsCount(value.length, max)}</span>
      {full && max !== undefined && <span className="err">{m.toolsFull(max)}</span>}
    </>
  );
}

interface GroupProps {
  readonly title: string;
  readonly names: readonly string[];
  readonly value: readonly string[];
  readonly known: ReadonlyMap<string, Catalogue['tools'][number]>;
  readonly disabled: boolean;
  readonly toggle: (name: string, on: boolean) => void;
}

function Group({ title, names, value, known, disabled, toggle }: GroupProps) {
  const id = useId();
  return (
    <div role="group" aria-labelledby={id} className="flows-tools">
      <div id={id} className="flows-tools-title">{title}</div>
      {names.map((name) => {
        const tool = known.get(name);
        return (
          <div key={name} className="flows-tool">
            <Input id={`${id}-${name}`} type="checkbox" disabled={disabled} checked={value.includes(name)} onChange={(event) => { toggle(name, event.target.checked); }} />
            <label htmlFor={`${id}-${name}`}>{tool?.label ?? m.toolMissing(name)}</label>
            {tool?.stateChanging === true && <Pill tone="warning">{m.changesState}</Pill>}
          </div>
        );
      })}
    </div>
  );
}
