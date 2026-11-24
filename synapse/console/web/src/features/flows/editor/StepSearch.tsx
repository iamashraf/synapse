import { useState } from 'react';
import type { Catalogue, FlowGraph } from '@/api';
import { Dialog, DialogBody, Icon, stepTypeLabel } from '@/ui';
import { edgeIds } from '../canvas';
import { messages } from '../messages';
import { eventLabel } from './labels';
import type { Selection } from './state';
import { rowsOf } from './StepList';
import './Palette.css';

const m = messages.editor.search;

interface Props {
  readonly open: boolean;
  readonly onClose: () => void;
  readonly graph: FlowGraph;
  readonly catalogue: Catalogue | undefined;
  readonly onPick: (selection: Selection) => void;
}

/** Ctrl+K: find a step or an outcome by id, type label or event, and select it. */
export function StepSearch({ open, onClose, graph, catalogue, onPick }: Props) {
  return (
    <Dialog open={open} onClose={onClose} title={m.title}>
      <Body graph={graph} catalogue={catalogue} onPick={(selection) => { onPick(selection); onClose(); }} />
    </Dialog>
  );
}

function Body({ graph, catalogue, onPick }: Pick<Props, 'graph' | 'catalogue' | 'onPick'>) {
  const [text, setText] = useState('');
  const [at, setAt] = useState(0);
  const keys = edgeIds(graph);
  const entries = rowsOf(graph).flatMap((row) => {
    if (row.selection.kind === 'node') {
      const node = graph.nodes.find((n) => n.id === row.selection.id);
      const type = stepTypeLabel(node?.type ?? '');
      return [{ selection: row.selection, label: m.step(row.selection.id, type), haystack: `${row.selection.id} ${type} ${node?.type ?? ''}` }];
    }
    const edge = graph.edges[keys.indexOf(row.selection.id)];
    return edge ? [{ selection: row.selection, label: m.outcome(edge.from, edge.event, edge.to), haystack: `${edge.from} ${edge.event} ${eventLabel(edge.event, catalogue)} ${edge.to}` }] : [];
  });
  const needle = text.trim().toLowerCase();
  const shown = needle === '' ? entries : entries.filter((e) => e.haystack.toLowerCase().includes(needle));
  const current = Math.min(at, shown.length - 1);
  return (
    <DialogBody>
      <div className="flows-flyout-search">
        <Icon name="search" size="sm" />
        <input
          autoFocus
          type="search"
          className="in"
          aria-label={m.field}
          aria-describedby="flows-search-hint"
          value={text}
          onChange={(event) => { setText(event.target.value); setAt(0); }}
          onKeyDown={(event) => {
            if (event.key === 'ArrowDown') setAt(Math.min(current + 1, shown.length - 1));
            else if (event.key === 'ArrowUp') setAt(Math.max(current - 1, 0));
            else if (event.key === 'Enter') { const pick = shown[current]; if (pick) onPick(pick.selection); }
            else return;
            event.preventDefault();
          }}
        />
      </div>
      <p className="hint" id="flows-search-hint">{m.hint}</p>
      {shown.length === 0 ? <p className="hint">{m.noMatch}</p> : (
        <ul className="flows-search-list" aria-label={m.results}>
          {shown.map((e, i) => (
            <li key={`${e.selection.kind}:${e.selection.id}`}>
              <button type="button" className={`flows-flyout-item${i === current ? ' is-current' : ''}`} aria-current={i === current} onClick={() => { onPick(e.selection); }}>{e.label}</button>
            </li>
          ))}
        </ul>
      )}
    </DialogBody>
  );
}
