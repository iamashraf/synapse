import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, request } from '@/api';
import { Banner, Button, IconButton, IdText, PanelErrorBoundary, Pill, UntrustedText, useToast } from '@/ui';
import { FlowCanvas, layoutFlow, VersionData } from '../canvas';
import { messages } from '../messages';
import { useCatalogue } from '../queries';
import { AddStep } from './AddStep';
import { Dock } from './Dock';
import { EditorBar, type EditorView } from './EditorBar';
import { Inspector } from './Inspector';
import { blockingCount, placeIssues } from './issues';
import { saveProblem, type SaveProblem } from './saveProblem';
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
  /** The main view. Every view keeps the editor mounted, so edits and undo survive a switch. */
  readonly view: EditorView;
  /** The bar: identity at the start, publishing at the end. */
  readonly barStart: ReactNode;
  readonly barEnd?: ReactNode;
  /** What the Changes view shows over the canvas (Task 8 replaces it). */
  readonly changes?: ReactNode;
}

const isTextEntry = (target: EventTarget | null) =>
  target instanceof HTMLElement && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName));

/** One version: the bar, the canvas (or the step list) with floating tools, a closable dock, live region. The canvas only gets callbacks. */
export function FlowEditable({ flow, version, barStart, barEnd, ...rest }: Props) {
  // The bar is the same element while the version loads, fails or changes: the Editor portals its editing controls into the slot.
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  return (
    <PanelErrorBoundary what="the flow editor">
      <div className="flows-editable">
        <EditorBar start={barStart} end={barEnd}><span ref={setSlot} className="flows-bar-slot" /></EditorBar>
        <VersionData flow={flow} version={version}>
          {(data) => <Editor key={`${data.name}:${data.version}`} flow={flow} version={data.version} graph={data.graph} layout={data.layout} sha={data.sha256} slot={slot} {...rest} />}
        </VersionData>
      </div>
    </PanelErrorBoundary>
  );
}

function Editor({ flow, version, graph, layout, sha, onDirtyChange, onSaved, onReload, readOnlyReason, view, changes, slot }: Pick<Parameters<typeof useFlowEditor>[0], 'graph' | 'layout'> & Omit<Props, 'version' | 'barStart' | 'barEnd'> & { readonly version: string; readonly sha: string; readonly slot: HTMLElement | null }) {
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
  const [asList, setAsList] = useState(false);
  const [showReturns, setShowReturns] = useState(false);
  const [dismissed, setDismissed] = useState<object | null>(null);
  const stage = useRef<HTMLDivElement>(null);
  const main = useRef<HTMLDivElement>(null);
  // The dock is open while something is selected. Escape or Close panel dismisses it for that selection; any new selection (click, list row, added step) opens it again.
  const { selection } = state;
  const dockOpen = selection.kind !== null && dismissed !== selection;
  const closeDock = () => {
    setDismissed(selection);
    const node = selection.kind === 'node' && selection.id !== null ? stage.current?.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(selection.id)}"] .flows-canvas-node`) : null;
    (node ?? stage.current?.querySelector<HTMLElement>('.flows-canvas') ?? main.current)?.focus();
  };
  // The deleted step's button is gone: park focus on the stage so it never falls to the page body.
  const { remove: removeSelection, select } = editor;
  const remove = useCallback(() => { removeSelection(); window.setTimeout(() => { main.current?.focus(); }, 0); }, [removeSelection]);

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

  const { setStart } = editor;
  const makeStart = useCallback(() => { if (selection.kind === 'node' && selection.id !== null) setStart(selection.id); }, [selection, setStart]);
  const tools = (
    <>
      {!readOnly && <AddStep onAdd={(type) => { editor.addStep(type); }} />}
      <Button icon="list" aria-pressed={asList} onClick={() => { setAsList((on) => !on); }}>{messages.editor.list.list}</Button>
    </>
  );
  const edit = readOnly ? undefined : { updateNode: editor.updateNode, updateEdge: editor.updateEdge, setStart: editor.setStart, remove };
  // The bar shows one status: the Save reason text when there are no edits, else the Unsaved pill or the check text. Quiet check text is announced, not shown.
  const checkText = check.status === 'checking' ? sv.checking : check.status === 'failed' ? sv.checkFailed : check.current && errors === 0 ? sv.checked : '';
  const middle = readOnly ? null : (
    <>
      <IconButton icon="undo" label={t.tip(t.undo, 'Ctrl+Z')} disabled={!editor.canUndo} onClick={undo} />
      <IconButton icon="redo" label={t.tip(t.redo, 'Ctrl+Shift+Z')} disabled={!editor.canRedo} onClick={redo} />
      {dirty && <Pill tone="warning">{t.dirty}</Pill>}
      <span className={checkText === sv.checked || !dirty ? 'sr' : 'hint'} aria-live="polite">{checkText}</span>
      {check.current && errors > 0 && <Pill tone="danger">{sv.problems(errors)}</Pill>}
      <Button variant="primary" loading={saving} {...(saveReason !== undefined ? { disabledReason: saveReason, reasonAs: errors > 0 && check.current && dirty ? 'tooltip' as const : 'text' as const } : {})} onClick={() => { void save(); }}>{sv.button}</Button>
    </>
  );
  const unplaced = !readOnly && check.current ? placed.unplaced : [];
  return (
    <div className="flows-editable-body">
      {slot !== null && middle !== null && createPortal(middle, slot)}
      <div
        ref={stage}
        className="flows-stage flows-editor-stage"
        hidden={view === 'versions'}
        onKeyDown={(event) => { if (event.key === 'Escape' && dockOpen && !event.defaultPrevented && !isTextEntry(event.target)) closeDock(); }}
      >
        <div className="flows-stage-main" ref={main} tabIndex={-1}>
          {asList ? (
            <>
              <div className="flows-stage-list">
                <StepList graph={state.graph} catalogue={catalogue} selection={state.selection} onSelect={select} onDelete={readOnly ? undefined : remove} onConnect={readOnly ? undefined : editor.connect} issues={readOnly ? undefined : placed.byId} />
              </div>
              <div className="flows-stage-tools" role="group" aria-label={messages.editor.tools.label}>{tools}</div>
            </>
          ) : (
            <div className="flows-stage-canvas">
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
                onDuplicate={readOnly ? undefined : editor.duplicate}
                onMakeStart={readOnly ? undefined : makeStart}
                // Read only, Tidy changes only this view: nothing can be saved.
                onTidy={() => { editor.tidy(layoutFlow(state.graph, catalogue).positions); }}
                showReturns={showReturns}
                onToggleReturns={() => { setShowReturns((on) => !on); }}
                tools={tools}
              />
            </div>
          )}
          <div className="flows-stage-float">
            {problem && (
              <Banner tone="danger" title={problem.title} action={problem.kind === 'stale' ? <Button size="sm" loading={reloading} onClick={reload}>{sv.reload}</Button> : undefined}>
                {problem.body}
                {problem.ref !== undefined && <> {sv.reference} <IdText value={problem.ref} label="reference" copy /></>}
              </Banner>
            )}
          </div>
          {view === 'changes' && changes !== undefined && <div className="flows-stage-changes">{changes}</div>}
        </div>
        {dockOpen && (
          <Dock label={messages.editor.dock.label} onClose={closeDock}>
            <Inspector graph={state.graph} catalogue={catalogue} selection={state.selection} select={select} edit={edit} reason={readOnlyReason} issues={readOnly ? undefined : placed.byId} />
            {unplaced.length > 0 && (
              <>
                <h3>{messages.editor.dock.problems}</h3>
                <ul className="flows-unplaced" aria-label={sv.unplacedLabel}>
                  {unplaced.map((i, n) => <li key={`${i.code}:${String(n)}`}>{messages.editor.inspector.issueLine(i.severity)} <UntrustedText text={i.message} /></li>)}
                </ul>
              </>
            )}
          </Dock>
        )}
      </div>
      <div className="sr" role="status" aria-live="polite">{state.notice}</div>
    </div>
  );
}
