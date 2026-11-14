import { useCallback, useEffect, useRef, useState } from 'react';
import { IconButton, PanelErrorBoundary, Pill, Segmented } from '@/ui';
import { FlowCanvas, VersionData } from '../canvas';
import { messages } from '../messages';
import { useCatalogue } from '../queries';
import { Inspector } from './Inspector';
import { Palette } from './Palette';
import { StepList } from './StepList';
import { useFlowEditor } from './useFlowEditor';
import './FlowEditable.css';

interface Props {
  readonly flow: string;
  readonly version: string;
  readonly onDirtyChange: (dirty: boolean) => void;
  /** Set when this version cannot be edited: why. The canvas, list and inspector stay, read only. */
  readonly readOnlyReason?: string | undefined;
}

const isTextEntry = (target: EventTarget | null) =>
  target instanceof HTMLElement && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName));

/** One latest version, editable: palette, toolbar, canvas, live region. The canvas only gets callbacks. */
export function FlowEditable({ flow, version, onDirtyChange, readOnlyReason }: Props) {
  return (
    <PanelErrorBoundary what="the flow editor">
      <VersionData flow={flow} version={version}>
        {(data) => <Editor key={`${data.name}:${data.version}`} graph={data.graph} layout={data.layout} sha={data.sha256} onDirtyChange={onDirtyChange} readOnlyReason={readOnlyReason} />}
      </VersionData>
    </PanelErrorBoundary>
  );
}

function Editor({ graph, layout, sha, onDirtyChange, readOnlyReason }: Pick<Parameters<typeof useFlowEditor>[0], 'graph' | 'layout'> & { readonly sha: string; readonly onDirtyChange: (dirty: boolean) => void; readonly readOnlyReason: string | undefined }) {
  const catalogue = useCatalogue().data;
  const editor = useFlowEditor({ graph, layout, key: sha }, catalogue);
  const { state, dirty, undo, redo } = editor;
  const t = messages.editor.toolbar;
  const readOnly = readOnlyReason !== undefined;
  const [view, setView] = useState<'canvas' | 'list'>('canvas');
  const views = useRef<HTMLDivElement>(null);
  // The deleted step's button is gone: park focus on the views so it never falls to the page body.
  const { remove: removeSelection } = editor;
  const remove = useCallback(() => { removeSelection(); window.setTimeout(() => { views.current?.focus(); }, 0); }, [removeSelection]);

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
      if (readOnly || !(event.ctrlKey || event.metaKey) || event.altKey || isTextEntry(event.target)) return;
      const key = event.key.toLowerCase();
      if (key === 'z' && !event.shiftKey) undo();
      else if ((key === 'z' && event.shiftKey) || key === 'y') redo();
      else return;
      event.preventDefault();
    };
    window.addEventListener('keydown', onKey);
    return () => { window.removeEventListener('keydown', onKey); };
  }, [undo, redo, readOnly]);

  const edit = readOnly ? undefined : { updateNode: editor.updateNode, updateEdge: editor.updateEdge, setStart: editor.setStart, remove };
  return (
    <div className="flows-editable">
      {!readOnly && (
        <div className="flows-toolbar" role="toolbar" aria-label={t.label}>
          <IconButton icon="undo" label={t.tip(t.undo, 'Ctrl+Z')} disabled={!editor.canUndo} onClick={undo} />
          <IconButton icon="redo" label={t.tip(t.redo, 'Ctrl+Shift+Z')} disabled={!editor.canRedo} onClick={redo} />
          <IconButton icon="trash" label={t.tip(t.remove, 'Delete')} disabled={state.selection.kind === null} onClick={remove} />
          {dirty && <Pill tone="warning">{t.dirty}</Pill>}
        </div>
      )}
      <div className="flows-editor-stage flows-editable-stage">
        {!readOnly && <Palette onAdd={(type) => { editor.addStep(type); }} />}
        <div className="flows-views" data-view={view} ref={views} tabIndex={-1}>
          <div className="flows-views-switch"><Segmented label={messages.editor.list.view} value={view} onChange={setView} options={[{ value: 'canvas', label: messages.editor.list.canvas }, { value: 'list', label: messages.editor.list.list }]} /></div>
          <div className="flows-editable-canvas">
            <FlowCanvas
              graph={state.graph}
              layout={state.layout}
              catalogue={catalogue}
              readOnly={readOnly}
              selection={state.selection}
              onSelect={editor.select}
              onMoveNode={readOnly ? undefined : editor.move}
              onMoveEnd={readOnly ? undefined : editor.moveEnd}
              onConnect={readOnly ? undefined : editor.connect}
              onDelete={readOnly ? undefined : remove}
            />
          </div>
          <details className="flows-views-list" open>
            <summary>{messages.editor.list.title}</summary>
            <StepList graph={state.graph} catalogue={catalogue} selection={state.selection} onSelect={editor.select} onDelete={readOnly ? undefined : remove} onConnect={readOnly ? undefined : editor.connect} />
          </details>
        </div>
        <Inspector graph={state.graph} catalogue={catalogue} selection={state.selection} select={editor.select} edit={edit} reason={readOnlyReason} />
      </div>
      <div className="sr" role="status" aria-live="polite">{state.notice}</div>
    </div>
  );
}
