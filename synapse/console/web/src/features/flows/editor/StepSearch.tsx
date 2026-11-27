import { useState } from 'react';
import type { Catalogue, FlowGraph } from '@/api';
import { Autocomplete, Dialog, DialogBody, stepTypeLabel } from '@/ui';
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
  return (
    <DialogBody>
      <Autocomplete
        icon="search"
        inline
        autoFocus
        type="search"
        aria-label={m.field}
        aria-describedby="flows-search-hint"
        value={text}
        onValueChange={setText}
        items={shown.map((e) => ({ id: `${e.selection.kind}:${e.selection.id}`, label: e.label }))}
        listLabel={m.results}
        emptyText={m.noMatch}
        onPick={(item) => { const pick = shown.find((e) => `${e.selection.kind}:${e.selection.id}` === item.id); if (pick) onPick(pick.selection); }}
      />
      <p className="hint" id="flows-search-hint">{m.hint}</p>
    </DialogBody>
  );
}
