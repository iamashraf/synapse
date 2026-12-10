import type { UseQueryResult } from '@tanstack/react-query';
import type { Catalogue } from '@/api';
import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { Autocomplete, EmptyState, ErrorState, Icon, IconButton, SkeletonRows, stepTypeLabel } from '@/ui';
import { kindOf } from '../canvas';
import { messages } from '../messages';
import './Palette.css';

const text = messages.editor.palette;
export const groupOf: Readonly<Record<string, keyof typeof text.groups>> = { agent: 'talk', say: 'talk', collect: 'talk', confirm: 'act', review: 'act', action: 'act', call: 'finish', escalate: 'finish', end: 'finish' };
const order = ['talk', 'act', 'finish', 'other'] as const;
/** Catalogue order is the server's; the flyout lists the known types the way the mockup does, then the rest. */
const rank = (type: string) => { const at = Object.keys(groupOf).indexOf(type); return at < 0 ? Number.MAX_SAFE_INTEGER : at; };

/** The step-type flyout over the canvas. Click or Enter adds a step; Escape closes. It overlays the canvas, so it never takes canvas width. */
interface Props {
  readonly query: Pick<UseQueryResult<Catalogue>, 'data' | 'isError' | 'refetch'>;
  readonly open: boolean;
  readonly onClose: () => void;
  /** Focus or a click went elsewhere: close without taking focus back. `next` is where it went. */
  readonly onLeave: (next: Node) => void;
  readonly onAdd: (type: string) => void;
}

export function Palette({ open, ...rest }: Props) {
  return open ? <Flyout {...rest} /> : null;
}

function Flyout({ query, onClose, onLeave, onAdd }: Omit<Props, 'open'>) {
  const [search, setSearch] = useState('');
  const root = useRef<HTMLElement>(null);
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => { field.current?.focus(); }, []);
  useEffect(() => {
    const away = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) onLeave(event.target as Node); };
    document.addEventListener('pointerdown', away);
    return () => { document.removeEventListener('pointerdown', away); };
  }, [onLeave]);

  const needle = search.trim().toLowerCase();
  const types = [...(query.data?.stepTypes ?? [])].sort((a, b) => rank(a.type) - rank(b.type)).map((t) => ({ type: t.type, label: stepTypeLabel(t.type), about: text.about[t.type] ?? '', group: groupOf[t.type] ?? 'other' }));
  const shown = types.filter((t) => needle === '' || `${t.label} ${t.about}`.toLowerCase().includes(needle));
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); onClose(); return; }
    if (event.key === 'Tab') {
      // Tab past either end leaves the flyout: close it and let focus move on.
      const ends = [...(root.current?.querySelectorAll<HTMLElement>('button, input') ?? [])].filter((e) => e.tabIndex >= 0); // Base UI adds a hidden, untabbable input
      if (document.activeElement === ends[event.shiftKey ? 0 : ends.length - 1]) onLeave(document.activeElement);
    }
  };

  // Arrows, Enter and the active option are the Autocomplete's (combobox and listbox roles); the flyout keeps Escape and Tab-out.
  const list = (
    <Autocomplete
      ref={field}
      icon="search"
      inline
      type="search"
      aria-label={text.search}
      placeholder={text.search}
      value={search}
      onValueChange={setSearch}
      listLabel={text.flyout}
      emptyText={text.noMatch}
      groups={order.map((g) => ({ id: g, label: text.groups[g] }))}
      items={shown.map((t) => ({
        id: t.type,
        label: t.label,
        name: text.add(t.label),
        group: t.group,
        content: (
          <span className={`flows-flyout-item flows-canvas-kind-${kindOf(t.type).group}`}>
            <span className="flows-flyout-icon"><Icon name={kindOf(t.type).icon} /></span>
            <span><b>{t.label}</b>{t.about !== '' && <small>{t.about}</small>}</span>
          </span>
        ),
      }))}
      onPick={(item) => { onAdd(item.id); }}
    />
  );
  let state;
  if (query.isError) state = <ErrorState title={text.error.title} onRetry={() => { void query.refetch(); }}>{text.error.body}</ErrorState>;
  else if (!query.data) state = <SkeletonRows label={text.loading} />;
  else if (types.length === 0) state = <EmptyState title={text.empty.title}>{text.empty.body}</EmptyState>;

  return (
    <aside ref={root} className="flows-flyout" aria-label={text.flyout} onKeyDown={onKeyDown} onBlur={(event) => { const next = event.relatedTarget; if (next instanceof Node && !event.currentTarget.contains(next)) onLeave(next); }}>
      <div className="flows-flyout-head">
        <h3>{text.flyout}</h3>
        <IconButton icon="x" label={text.close} onClick={onClose} />
      </div>
      <p className="hint">{text.hint}</p>
      <div className="flows-flyout-list">{state ?? list}</div>
    </aside>
  );
}
