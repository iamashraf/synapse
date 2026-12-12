import { useId, useState } from 'react';
import type { Catalogue } from '@/api';
import { TOOL_KINDS } from '@/api/schemas';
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
  /** Id of the text that says why the field is read only. */
  readonly reasonId?: string | undefined;
  readonly onChange: (next: readonly string[]) => void;
  /** The step's agent is in the catalogue. When it is not, there is no agent group, and the field says so. */
  readonly agentKnown: boolean;
}

/** A checklist of tools: the agent's own first, then one group per kind. A ticked tool the catalogue lacks stays ticked, in a last group. */
export function ToolsField({ value, agentKnown, agentTools, tools, max, disabled, reasonId, onChange }: Props) {
  const [refusal, setFull] = useState<string | null>(null);
  // The refusal only stands while the list is still full: an undo or another change clears it.
  const full = refusal !== null && max !== undefined && value.length >= max ? refusal : null;
  const id = useId();
  const describedBy = [`${id}-count`, full !== null ? `${id}-error` : undefined, disabled ? reasonId : undefined].filter(Boolean).join(' ');
  const known = new Map(tools.map((t) => [t.name, t]));
  const mine = agentTools;
  const byKind = [...TOOL_KINDS, 'unknown' as const].map((kind) => ({ kind, names: tools.filter((t) => t.kind === kind && !agentTools.includes(t.name)).map((t) => t.name) }));
  const missing = value.filter((n) => !known.has(n) && !agentTools.includes(n));
  const toggle = (name: string, on: boolean) => {
    if (disabled) return;
    if (on && max !== undefined && value.length >= max) { setFull(name); return; }
    setFull(null);
    onChange(on ? [...value, name] : value.filter((v) => v !== name));
  };
  const group = { value, known, disabled, describedBy, refused: full, toggle };
  return (
    <>
      {!agentKnown && <p className="hint">{m.toolsNoAgent}</p>}
      {mine.length > 0 && <Group title={m.toolsMine} names={mine} {...group} />}
      {byKind.map(({ kind, names }) => names.length > 0 && <Group key={kind} title={m.toolKinds[kind]} names={names} {...group} />)}
      {missing.length > 0 && <Group title={m.toolsOther} names={missing} {...group} />}
      <span className="hint" id={`${id}-count`}>{m.toolsCount(value.length, max)}</span>
      {full !== null && max !== undefined && <span className="err" id={`${id}-error`} role="alert">{m.toolsFull(max)}</span>}
    </>
  );
}

interface GroupProps {
  readonly title: string;
  readonly names: readonly string[];
  readonly value: readonly string[];
  readonly known: ReadonlyMap<string, Catalogue['tools'][number]>;
  readonly disabled: boolean;
  readonly describedBy: string;
  readonly refused: string | null;
  readonly toggle: (name: string, on: boolean) => void;
}

function Group({ title, names, value, known, disabled, describedBy, refused, toggle }: GroupProps) {
  const id = useId();
  return (
    <div role="group" aria-labelledby={id} className="flows-tools">
      <div id={id} className="flows-tools-title">{title}</div>
      {names.map((name) => {
        const tool = known.get(name);
        return (
          <div key={name} className="flows-tool">
            <Input id={`${id}-${name}`} type="checkbox" aria-disabled={disabled || undefined} aria-describedby={describedBy} aria-invalid={refused === name || undefined} checked={value.includes(name)} onChange={(event) => { toggle(name, event.target.checked); }} />
            <label htmlFor={`${id}-${name}`}>{tool?.label ?? m.toolMissing(name)}</label>
            {tool?.stateChanging === true && <Pill tone="warning">{m.changesState}</Pill>}
            {tool !== undefined && tool.state !== 'active' && <Pill tone="locked">{m.notActive}</Pill>}
          </div>
        );
      })}
    </div>
  );
}
