import { useEffect } from 'react';
import { IconButton, PanelErrorBoundary, Pill } from '@/ui';
import { FlowCanvas, VersionData } from '../canvas';
import { messages } from '../messages';
import { useCatalogue } from '../queries';
import { Palette } from './Palette';
import { useFlowEditor } from './useFlowEditor';
import './FlowEditable.css';

interface Props {
  readonly flow: string;
  readonly version: string;
  readonly onDirtyChange: (dirty: boolean) => void;
}

const isTextEntry = (target: EventTarget | null) =>
  target instanceof HTMLElement && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName));

/** One latest version, editable: palette, toolbar, canvas, live region. The canvas only gets callbacks. */
export function FlowEditable({ flow, version, onDirtyChange }: Props) {
  return (
    <PanelErrorBoundary what="the flow editor">
      <VersionData flow={flow} version={version}>
        {(data) => <Editor key={`${data.name}:${data.version}`} graph={data.graph} layout={data.layout} sha={data.sha256} onDirtyChange={onDirtyChange} />}
      </VersionData>
    </PanelErrorBoundary>
  );
}

function Editor({ graph, layout, sha, onDirtyChange }: Pick<Parameters<typeof useFlowEditor>[0], 'graph' | 'layout'> & { readonly sha: string; readonly onDirtyChange: (dirty: boolean) => void }) {
  const catalogue = useCatalogue().data;
  const editor = useFlowEditor({ graph, layout, key: sha }, catalogue);
  const { state, dirty, undo, redo } = editor;
  const t = messages.editor.toolbar;

  useEffect(() => { onDirtyChange(dirty); }, [dirty, onDirtyChange]);
  useEffect(() => () => { onDirtyChange(false); }, [onDirtyChange]);
  useEffect(() => {
    if (!dirty) return undefined;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); };
    window.addEventListener('beforeunload', warn);
    return () => { window.removeEventListener('beforeunload', warn); };
  }, [dirty]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || isTextEntry(event.target)) return;
      const key = event.key.toLowerCase();
      if (key === 'z' && !event.shiftKey) undo();
      else if ((key === 'z' && event.shiftKey) || key === 'y') redo();
      else return;
      event.preventDefault();
    };
    window.addEventListener('keydown', onKey);
    return () => { window.removeEventListener('keydown', onKey); };
  }, [undo, redo]);

  return (
    <div className="flows-editable">
      <div className="flows-toolbar" role="toolbar" aria-label={t.label}>
        <IconButton icon="undo" label={t.tip(t.undo, 'Ctrl+Z')} disabled={!editor.canUndo} onClick={undo} />
        <IconButton icon="redo" label={t.tip(t.redo, 'Ctrl+Shift+Z')} disabled={!editor.canRedo} onClick={redo} />
        <IconButton icon="trash" label={t.tip(t.remove, 'Delete')} disabled={state.selection.kind === null} onClick={editor.remove} />
        {dirty && <Pill tone="warning">{t.dirty}</Pill>}
      </div>
      <div className="flows-editor-stage flows-editable-stage">
        <Palette onAdd={(type) => { editor.addStep(type); }} />
        <div className="flows-editable-canvas">
          <FlowCanvas
            graph={state.graph}
            layout={state.layout}
            catalogue={catalogue}
            readOnly={false}
            selection={state.selection}
            onSelect={editor.select}
            onMoveNode={editor.move}
            onMoveEnd={editor.moveEnd}
            onConnect={editor.connect}
            onDelete={editor.remove}
          />
        </div>
      </div>
      <div className="sr" role="status" aria-live="polite">{state.notice}</div>
    </div>
  );
}
