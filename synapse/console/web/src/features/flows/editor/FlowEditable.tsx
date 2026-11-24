import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, request, type FlowLayout, type FlowVersionInfo } from '@/api';
import { Banner, Button, IconButton, IdText, PanelErrorBoundary, Pill, useToast } from '@/ui';
import { FlowCanvas, layoutFlow, VersionData, type CanvasSelection } from '../canvas';
import { ChangeList } from '../components/ChangeList';
import { diffMarks } from '../diff';
import { messages } from '../messages';
import { useCatalogue, useVersionPair } from '../queries';
import { Dock } from './Dock';
import { EditorBar, type EditorView } from './EditorBar';
import { Inspector, type InspectorTab } from './Inspector';
import { blockingCount, placeIssues } from './issues';
import { Palette } from './Palette';
import { Problems } from './Problems';
import { saveProblem, type SaveProblem } from './saveProblem';
import { StepList } from './StepList';
import { Strip } from './Strip';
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
  /** The Changes view: the version to compare with, the version list for its select, and what sits at the foot of the list. */
  readonly changes?: undefined | { readonly from: string; readonly versions: readonly FlowVersionInfo[]; readonly onFrom: (version: string) => void; readonly foot: ReactNode };
  /** The Versions view, in place of the stage. The editor stays mounted behind it. */
  readonly versions?: ReactNode;
}
const noSelection: CanvasSelection = { kind: null, id: null };

const isTextEntry = (target: EventTarget | null) =>
  target instanceof HTMLElement && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName));

/** One version: the bar, the canvas (or the step list) with floating tools, a closable dock, live region. The canvas only gets callbacks. */
export function FlowEditable({ flow, version, barStart, barEnd, versions, ...rest }: Props) {
  // The bar is the same element while the version loads, fails or changes: the Editor portals its editing controls into the slot.
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  return (
    <PanelErrorBoundary what="the flow editor">
      <div className="flows-editable">
        <EditorBar start={barStart} end={barEnd}><span ref={setSlot} className="flows-bar-slot" /></EditorBar>
        {/* The Editor stays mounted behind the Versions view, so edits and undo survive. */}
        <div className="flows-editable-data" hidden={rest.view === 'versions'}>
          <VersionData flow={flow} version={version}>
            {(data) => <Editor key={`${data.name}:${data.version}`} flow={flow} version={data.version} graph={data.graph} layout={data.layout} sha={data.sha256} slot={slot} {...rest} />}
          </VersionData>
        </div>
        {rest.view === 'versions' && versions}
      </div>
    </PanelErrorBoundary>
  );
}

function Editor({ flow, version, graph, layout, sha, onDirtyChange, onSaved, onReload, readOnlyReason, view, changes, slot }: Pick<Parameters<typeof useFlowEditor>[0], 'graph' | 'layout'> & Omit<Props, 'version' | 'barStart' | 'barEnd' | 'versions'> & { readonly version: string; readonly sha: string; readonly slot: HTMLElement | null }) {
  const catalogue = useCatalogue().data;
  const editor = useFlowEditor({ graph, layout, key: sha }, catalogue);
  const { state, dirty, undo, redo } = editor;
  const t = messages.editor.toolbar;
  const sv = messages.editor.save;
  const readOnly = readOnlyReason !== undefined;
  // The Changes view shows the saved version through the diff: nothing in it edits.
  const inChanges = view === 'changes' && changes !== undefined;
  const locked = readOnly || inChanges;
  const pair = useVersionPair(flow, changes?.from ?? '', version, inChanges);
  const diffed = useMemo(() => {
    const [a, b] = [pair.from.data, pair.to.data];
    if (!a || !b) return undefined;
    const { marks, merged } = diffMarks(a.graph, b.graph);
    // A removed step sits where it was saved, else where layoutFlow puts it.
    const gone: NonNullable<FlowLayout> = {};
    for (const n of merged.nodes) if (marks.nodes[n.id] === 'removed' && a.layout?.[n.id]) gone[n.id] = a.layout[n.id] ?? { x: 0, y: 0 };
    return { marks, merged, layout: { ...gone, ...(b.layout ?? {}) } };
  }, [pair.from.data, pair.to.data]);
  const [picked, setPicked] = useState<CanvasSelection>(noSelection);
  const [changesClosed, setChangesClosed] = useState(false);
  if (!inChanges && changesClosed) setChangesClosed(false);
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
  const saveReason = inChanges ? messages.diff.editingOff : !dirty ? sv.unchanged : check.current && errors > 0 ? sv.blocked(errors) : undefined;
  const [asList, setAsList] = useState(false);
  const [showReturns, setShowReturns] = useState(false);
  const [dismissed, setDismissed] = useState<object | null>(null);
  const [tab, setTab] = useState<InspectorTab>('parameters');
  const [flyout, setFlyout] = useState(false);
  const [problemsOpen, setProblemsOpen] = useState(false);
  /** A canvas drag ended on `to`: the form on Connections takes it as the target, once. */
  const [pending, setPending] = useState<{ readonly from: string; readonly to: string } | null>(null);
  const stage = useRef<HTMLDivElement>(null);
  const main = useRef<HTMLDivElement>(null);
  const addButton = useRef<HTMLButtonElement>(null);
  // The dock is open while something is selected, or while the problems list is shown. Escape or Close panel dismisses it for that selection; any new selection (click, list row, added step) opens it again.
  const { selection } = state;
  const issues = !readOnly && check.current ? check.issues : [];
  const problemsShown = problemsOpen && issues.length > 0;
  // Once a finished check finds nothing, the list is done: a later problem must not open the dock unasked.
  if (problemsOpen && check.current && issues.length === 0) setProblemsOpen(false);
  const warnings = issues.filter((i) => i.severity === 'warning').length;
  const dockOpen = !inChanges && ((selection.kind !== null && dismissed !== selection) || problemsShown);
  // Below this width a dock and the flyout together would cover the canvas: one at a time.
  const narrow = () => window.innerWidth < 1440;
  const closeFlyout = () => { setFlyout(false); addButton.current?.focus(); };
  const openFlyout = () => {
    if (narrow()) { setDismissed(selection); setProblemsOpen(false); }
    setFlyout(true);
  };
  const togglePalette = () => { if (flyout) closeFlyout(); else openFlyout(); };
  const closeDock = () => {
    setDismissed(selection);
    setProblemsOpen(false);
    const node = selection.kind === 'node' && selection.id !== null ? stage.current?.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(selection.id)}"] .flows-canvas-node`) : null;
    (node ?? stage.current?.querySelector<HTMLElement>('.flows-canvas') ?? main.current)?.focus();
  };
  // The deleted step's button is gone: park focus on the stage so it never falls to the page body.
  const { remove: removeSelection, select: selectInEditor } = editor;
  // A selection by the user ends the flyout: it is a transient picker.
  const select = useCallback((next: Parameters<typeof selectInEditor>[0]) => { setFlyout(false); selectInEditor(next); }, [selectInEditor, setFlyout]);
  const remove = useCallback(() => { removeSelection(); window.setTimeout(() => { main.current?.focus(); }, 0); }, [removeSelection]);

  // The drag's target is handed to Connections once, in the render that follows.
  useEffect(() => {
    if (pending === null) return undefined;
    const timer = window.setTimeout(() => { setPending(null); }, 0);
    return () => { window.clearTimeout(timer); };
  }, [pending]);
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
      if (locked || !(event.ctrlKey || event.metaKey) || event.altKey || isTextEntry(event.target)) return;
      const key = event.key.toLowerCase();
      if (key === 'z' && !event.shiftKey) undo();
      else if ((key === 'z' && event.shiftKey) || key === 'y') redo();
      else return;
      event.preventDefault();
    };
    window.addEventListener('keydown', onKey);
    return () => { window.removeEventListener('keydown', onKey); };
  }, [undo, redo, locked]);

  useEffect(() => {
    if (locked) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== 'n' || event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented || isTextEntry(event.target)) return;
      event.preventDefault();
      if (narrow()) { setDismissed(selection); setProblemsOpen(false); }
      setFlyout(true);
    };
    window.addEventListener('keydown', onKey);
    return () => { window.removeEventListener('keydown', onKey); };
  }, [locked, selection]);

  const { setStart } = editor;
  const makeStart = useCallback(() => { if (selection.kind === 'node' && selection.id !== null) setStart(selection.id); }, [selection, setStart]);
  const tools = (
    <>
      {!locked && <Button ref={addButton} icon="plus" aria-expanded={flyout} onClick={togglePalette}>{messages.editor.palette.button}</Button>}
      <Button icon="list" aria-pressed={asList} onClick={() => { setAsList((on) => !on); }}>{messages.editor.list.list}</Button>
    </>
  );
  const removeEdge = (id: string, from: string) => { selectInEditor({ kind: 'edge', id }); removeSelection(); selectInEditor({ kind: 'node', id: from }); };
  const edit = readOnly ? undefined : { updateNode: editor.updateNode, updateEdge: editor.updateEdge, setStart: editor.setStart, remove, removeEdge };
  const addFromFlyout = (type: string) => { editor.addStep(type); closeFlyout(); };
  const connectFrom = (from: string, to: string) => { select({ kind: 'node', id: from }); setTab('connections'); setPending({ from, to }); };
  // The bar shows one status: the Save reason text when there are no edits, else the Unsaved pill or the check text. Quiet check text is announced, not shown.
  const checkText = check.status === 'checking' ? sv.checking : check.status === 'failed' ? sv.checkFailed : '';
  const middle = readOnly ? null : (
    <>
      <IconButton icon="undo" label={t.tip(t.undo, 'Ctrl+Z')} disabled={inChanges || !editor.canUndo} onClick={undo} />
      <IconButton icon="redo" label={t.tip(t.redo, 'Ctrl+Shift+Z')} disabled={inChanges || !editor.canRedo} onClick={redo} />
      {dirty && <Pill tone="warning">{t.dirty}</Pill>}
      <span className={!dirty ? 'sr' : 'hint'} aria-live="polite">{checkText}</span>
      <span aria-live="polite">
        {check.current && (errors > 0 || warnings > 0
          ? <button type="button" className="flows-pill-button" aria-expanded={problemsShown} onClick={() => { if (narrow()) setFlyout(false); setProblemsOpen((on) => !on); }}><Pill tone={errors > 0 ? 'danger' : 'warning'}>{errors > 0 ? messages.editor.problems.pill(errors) : messages.editor.problems.warnings(warnings)}</Pill></button>
          : <Pill tone="verified">{messages.editor.problems.none}</Pill>)}
      </span>
      <Button variant="primary" loading={saving} {...(saveReason !== undefined ? { disabledReason: saveReason, reasonAs: inChanges || (errors > 0 && check.current && dirty) ? 'tooltip' as const : 'text' as const } : {})} onClick={() => { void save(); }}>{sv.button}</Button>
    </>
  );
  return (
    <div className="flows-editable-body">
      {slot !== null && middle !== null && createPortal(middle, slot)}
      <div
        ref={stage}
        className="flows-stage flows-editor-stage"
        onKeyDown={(event) => { if (event.key === 'Escape' && dockOpen && !event.defaultPrevented && !isTextEntry(event.target)) closeDock(); }}
      >
        <div className="flows-stage-main" ref={main} tabIndex={-1}>
          {asList && !inChanges ? (
            <>
              <div className="flows-stage-list">
                <StepList graph={state.graph} selection={state.selection} onSelect={select} onDelete={readOnly ? undefined : remove} issues={readOnly ? undefined : placed.byId} />
              </div>
              <div className="flows-stage-tools" role="group" aria-label={messages.editor.tools.label}>{tools}</div>
            </>
          ) : (
            <div className="flows-stage-canvas">
              <FlowCanvas
                // Entering and leaving Changes starts from a fresh fit.
                key={inChanges ? 'changes' : 'editor'}
                graph={inChanges && diffed ? diffed.merged : state.graph}
                layout={inChanges && diffed ? diffed.layout : state.layout}
                catalogue={catalogue}
                readOnly={locked}
                {...(locked ? {} : { issues: placed.byId })}
                {...(inChanges && diffed ? { diff: diffed.marks } : {})}
                selection={inChanges ? picked : state.selection}
                onSelect={inChanges ? setPicked : select}
                onMoveNode={readOnly ? undefined : editor.move}
                onMoveEnd={readOnly ? undefined : editor.moveEnd}
                onConnect={readOnly ? undefined : connectFrom}
                onAddFirst={readOnly ? undefined : openFlyout}
                onDelete={readOnly ? undefined : remove}
                onDuplicate={readOnly ? undefined : editor.duplicate}
                onMakeStart={readOnly ? undefined : makeStart}
                // Read only, Tidy changes only this view: nothing can be saved.
                onTidy={inChanges ? undefined : () => { editor.tidy(layoutFlow(state.graph, catalogue).positions); }}
                showReturns={showReturns}
                onToggleReturns={() => { setShowReturns((on) => !on); }}
                tools={inChanges ? (changesClosed ? <Button icon="list" onClick={() => { setChangesClosed(false); }}>{messages.diff.show}</Button> : undefined) : tools}
              />
            </div>
          )}
          <div className="flows-stage-float">
            {inChanges && dirty && <Strip tone="warning" icon="alert">{messages.diff.unsaved}</Strip>}
            {problem && (
              <Banner tone="danger" title={problem.title} action={problem.kind === 'stale' ? <Button size="sm" loading={reloading} onClick={reload}>{sv.reload}</Button> : undefined}>
                {problem.body}
                {problem.ref !== undefined && <> {sv.reference} <IdText value={problem.ref} label="reference" copy /></>}
              </Banner>
            )}
          </div>
          {!locked && <Palette open={flyout} onClose={closeFlyout} onLeave={(next) => { if (!addButton.current?.contains(next)) setFlyout(false); }} onAdd={addFromFlyout} />}
        </div>
        {inChanges && !changesClosed && (
          <Dock label={messages.diff.dockLabel} onClose={() => { setChangesClosed(true); }}>
            <ChangeList flow={flow} from={changes.from} to={version} versions={changes.versions} onFrom={changes.onFrom} onPick={(id) => { setPicked({ kind: 'node', id }); }} foot={changes.foot} />
          </Dock>
        )}
        {dockOpen && (
          <Dock label={messages.editor.dock.label} onClose={closeDock}>
            {problemsShown && <Problems issues={issues} graph={state.graph} onJump={select} />}
            {selection.kind !== null && dismissed !== selection && (
              <Inspector
                graph={state.graph}
                catalogue={catalogue}
                selection={state.selection}
                select={select}
                edit={edit}
                reason={readOnlyReason}
                issues={readOnly ? undefined : placed.byId}
                tab={tab}
                onTab={setTab}
                focusEdge={selection.kind === 'edge' ? (selection.id ?? undefined) : undefined}
                connect={readOnly ? undefined : (from, to, event) => { editor.connect(from, to, event); }}
                pendingTarget={pending !== null && selection.kind === 'node' && selection.id === pending.from ? pending.to : undefined}
              />
            )}
          </Dock>
        )}
      </div>
      <div className="sr" role="status" aria-live="polite">{state.notice}</div>
    </div>
  );
}
