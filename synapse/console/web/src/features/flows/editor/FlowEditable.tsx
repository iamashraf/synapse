import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, request } from '@/api';
import { Banner, Button, IconButton, IdText, PanelErrorBoundary, Pill, Segmented, UntrustedText, useToast } from '@/ui';
import { FlowCanvas, VersionData } from '../canvas';
import { messages } from '../messages';
import { useCatalogue } from '../queries';
import { Inspector } from './Inspector';
import { AddStep } from './AddStep';
import { blockingCount, placeIssues } from './issues';
import { saveProblem, type SaveProblem } from './saveProblem';
import type { Selection } from './state';
import { StepList } from './StepList';
import { useFlowEditor } from './useFlowEditor';
import { useValidation } from './useValidation';
import './FlowEditable.css';

interface Props {
  readonly flow: string;
  readonly version: string;
  readonly onDirtyChange: (dirty: boolean) => void;
  /** A draft was saved as this version and the version list is fresh: open it. */
  readonly onSaved: (version: string) => void;
  /** Open the newest version, asking before edits are discarded. */
  readonly onReload: () => Promise<void>;
  /** Set when this version cannot be edited: why. The canvas, list and inspector stay, read only. */
  readonly readOnlyReason?: string | undefined;
}

const isTextEntry = (target: EventTarget | null) =>
  target instanceof HTMLElement && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName));

/** One latest version, editable: toolbar with Add step, canvas, side panel (settings or steps), live region. The canvas only gets callbacks. */
export function FlowEditable({ flow, version, onDirtyChange, onSaved, onReload, readOnlyReason }: Props) {
  return (
    <PanelErrorBoundary what="the flow editor">
      <VersionData flow={flow} version={version}>
        {(data) => <Editor key={`${data.name}:${data.version}`} flow={flow} version={data.version} graph={data.graph} layout={data.layout} sha={data.sha256} onDirtyChange={onDirtyChange} onSaved={onSaved} onReload={onReload} readOnlyReason={readOnlyReason} />}
      </VersionData>
    </PanelErrorBoundary>
  );
}

function Editor({ flow, version, graph, layout, sha, onDirtyChange, onSaved, onReload, readOnlyReason }: Pick<Parameters<typeof useFlowEditor>[0], 'graph' | 'layout'> & Pick<Props, 'flow' | 'version' | 'onDirtyChange' | 'onSaved' | 'onReload'> & { readonly sha: string; readonly readOnlyReason: string | undefined }) {
  const catalogue = useCatalogue().data;
  const editor = useFlowEditor({ graph, layout, key: sha }, catalogue);
  const { state, dirty, undo, redo } = editor;
  const t = messages.editor.toolbar;
  const sv = messages.editor.save;
  const readOnly = readOnlyReason !== undefined;
  const check = useValidation(state.graph, !readOnly);
  const placed = placeIssues(state.graph, check.issues, check.current);
  const errors = blockingCount(check.issues);
  const queryClient = useQueryClient();
  const { push } = useToast();
  const [saving, setSaving] = useState(false);
  const [reloading, setReloading] = useState(false);
  const [problem, setProblem] = useState<SaveProblem | null>(null);
  const { graph: draft, layout: draftLayout } = state;
  const save = async () => {
    setSaving(true);
    setProblem(null);
    try {
      const ack = await request(endpoints.createDraft, { params: { name: flow }, body: { graph: draft, layout: draftLayout, base: { version, sha256: sha } } });
      // The version list must know the new version before the screen opens it.
      await queryClient.invalidateQueries({ queryKey: apiQuery(endpoints.flows).queryKey });
      push({ tone: 'success', title: sv.saved, body: sv.savedAs(ack.version) });
      onSaved(ack.version);
    } catch (error) {
      const found = saveProblem(error);
      if (found.issues) check.report(draft, found.issues);
      setProblem(found);
    } finally {
      setSaving(false);
    }
  };
  const reload = () => { setReloading(true); void onReload().finally(() => { setReloading(false); }); };
  const saveReason = !dirty ? sv.unchanged : check.current && errors > 0 ? sv.blocked(errors) : undefined;
  const [view, setView] = useState<'canvas' | 'list'>('canvas');
  const [tab, setTab] = useState<'settings' | 'steps'>('settings');
  // The canvas and the Canvas/List switch (narrow screens) pick a tab; the Steps tab is one click away.
  const { select: selectRaw } = editor;
  const select = useCallback((selection: Selection) => { selectRaw(selection); setTab('settings'); }, [selectRaw, setTab]);
  const chooseView = (next: 'canvas' | 'list') => { setView(next); if (next === 'list') setTab('steps'); };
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
          <AddStep onAdd={(type) => { editor.addStep(type); }} />
          {dirty && <Pill tone="warning">{t.dirty}</Pill>}
          <div className="flows-toolbar-save">
            <span className="hint" aria-live="polite">
              {check.status === 'checking' ? sv.checking : check.status === 'failed' ? sv.checkFailed : check.current ? (errors > 0 ? '' : sv.checked) : ''}
            </span>
            {check.current && errors > 0 && <Pill tone="danger">{sv.problems(errors)}</Pill>}
            <Button variant="primary" loading={saving} {...(saveReason !== undefined ? { disabledReason: saveReason } : {})} onClick={() => { void save(); }}>{sv.button}</Button>
          </div>
        </div>
      )}
      {problem && (
        <Banner tone="danger" title={problem.title} action={problem.kind === 'stale' ? <Button size="sm" loading={reloading} onClick={reload}>{sv.reload}</Button> : undefined}>
          {problem.body}
          {problem.ref !== undefined && <> {sv.reference} <IdText value={problem.ref} label="reference" copy /></>}
        </Banner>
      )}
      {!readOnly && check.current && placed.unplaced.length > 0 && (
        <ul className="flows-unplaced" aria-label={sv.unplacedLabel}>
          {placed.unplaced.map((i, n) => <li key={`${i.code}:${String(n)}`}>{messages.editor.inspector.issueLine(i.severity)} <UntrustedText text={i.message} /></li>)}
        </ul>
      )}
      <div className="flows-editor-stage flows-editable-stage">
        <div className="flows-views" data-view={view} ref={views} tabIndex={-1}>
          <div className="flows-views-switch"><Segmented label={messages.editor.list.view} value={view} onChange={chooseView} options={[{ value: 'canvas', label: messages.editor.list.canvas }, { value: 'list', label: messages.editor.list.list }]} /></div>
          <div className="flows-editable-canvas">
            <FlowCanvas
              graph={state.graph}
              layout={state.layout}
              catalogue={catalogue}
              readOnly={readOnly}
              {...(readOnly ? {} : { issues: placed.byId })}
              selection={state.selection}
              onSelect={select}
              onMoveNode={readOnly ? undefined : editor.move}
              onMoveEnd={readOnly ? undefined : editor.moveEnd}
              onConnect={readOnly ? undefined : editor.connect}
              onDelete={readOnly ? undefined : remove}
            />
          </div>
        </div>
        <div className="flows-panel">
          <Segmented label={messages.editor.panel.label} value={tab} onChange={setTab} options={[{ value: 'settings', label: messages.editor.panel.settings }, { value: 'steps', label: messages.editor.panel.steps }]} />
          {tab === 'settings'
            ? <Inspector graph={state.graph} catalogue={catalogue} selection={state.selection} select={select} edit={edit} reason={readOnlyReason} issues={readOnly ? undefined : placed.byId} />
            : <StepList graph={state.graph} catalogue={catalogue} selection={state.selection} onSelect={editor.select} onDelete={readOnly ? undefined : remove} onConnect={readOnly ? undefined : editor.connect} issues={readOnly ? undefined : placed.byId} />}
        </div>
      </div>
      <div className="sr" role="status" aria-live="polite">{state.notice}</div>
    </div>
  );
}
