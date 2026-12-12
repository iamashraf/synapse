import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { endpoints, request, type FlowGraph, type FlowLayout, type FlowVersionInfo } from '@/api';
import { useMe } from '@/auth';
import { Button, ConfirmDialog, IconButton, IdText, PanelErrorBoundary, Pill, formatVersion, timeMs, useToast } from '@/ui';
import { edgeIds, FlowCanvas, layoutFlow, type CanvasSelection } from '../canvas';
import { ChangeList } from '../components/ChangeList';
import { diffMarks } from '../diff';
import { newestFirst, nextVersion } from '../format';
import { messages } from '../messages';
import { useVersionPair } from '../queries';
import { bpWide } from './cssToken';
import { Dock } from './Dock';
import { EditorBar, type EditorView } from './EditorBar';
import { Inspector, type InspectorTab } from './Inspector';
import { blockingCount, placeIssues } from './issues';
import { loadLayout, saveLayout } from './layoutStore';
import { clearOptionDrafts, discardUnsavedOptions, hasUnsavedOptions } from './OptionsField';
import { Palette } from './Palette';
import { graphOnly, MAX_STATE_KEYS, stateOf } from './flowState';
import { locate } from './issueText';
import { Problems } from './Problems';
import { saveProblem, type SaveProblem } from './saveProblem';
import { flowsSource, type EditorSource } from './source';
import { StepList } from './StepList';
import { StepSearch } from './StepSearch';
import { StatePanel } from './StatePanel';
import { Strip } from './Strip';
import type { Selection } from './state';
import { useFlowEditor } from './useFlowEditor';
import './FlowEditable.css';

/** The step a selection is about: the step itself, or the source of an edge. */
const stepOf = (graph: FlowGraph, s: Selection) => (s.kind === 'node' ? s.id : s.kind === 'edge' ? graph.edges[edgeIds(graph).indexOf(s.id)]?.from ?? null : null);

interface Props {
  readonly flow: string;
  readonly version: string;
  readonly onDirtyChange: (dirty: boolean) => void;
  /** A draft was saved as this version and the version list is fresh: open it. */
  readonly onSaved: (version: string, compareWith?: string) => void;
  /** A save was refused because `newest` exists: show the Changes view from this version to it, keeping the edits. */
  readonly onCompareNewest: (newest: string) => void;
  /** Set when this version cannot be edited: why. The canvas, list and inspector stay, read only. */
  readonly readOnlyReason?: string | undefined;
  /** The main view. Every view keeps the editor mounted, so edits and undo survive a switch. */
  readonly view: EditorView;
  /** The bar: identity at the start, publishing at the end. */
  readonly barStart: ReactNode;
  readonly barEnd?: ReactNode;
  /** The Changes view: the version to compare with, the version list for its select, and what sits at the foot of the list. */
  readonly changes?: undefined | { readonly from: string; /** The version Changes shows, when it is not the open one (after a conflict). */ readonly to?: string | undefined; readonly versions: readonly FlowVersionInfo[]; readonly onFrom: (version: string) => void; readonly foot: ReactNode };
  /** The tab panel the view tabs control: its id and the id of the selected tab. */
  readonly panel?: { readonly id: string; readonly labelledBy: string } | undefined;
  /** The Versions view, in place of the stage. The editor stays mounted behind it. */
  readonly versions?: ReactNode;
  /** Where the flow is read from and saved to. Defaults to the flows/ store. */
  readonly source?: EditorSource;
  readonly shell?: EditorShell;
}
/** What a host screen puts around the editor: tabs under the bar, strips on the canvas, a place for the dock, and its own Save wording. */
export interface EditorShell {
  readonly tabs?: ReactNode;
  /** Strips on the canvas, after the editor's own. A function gets the editor's Save, to save on a base the editor does not know. */
  readonly strips?: ReactNode | ((editor: { readonly save: (base: { readonly version: string; readonly sha256: string }) => Promise<void>; readonly saving: boolean }) => ReactNode);
  /** The dock renders here (a shared side slot) instead of right of the canvas, once the element exists. */
  readonly dockSlot?: HTMLElement | null;
  readonly onDockOpen?: (open: boolean) => void;
  readonly saveLabel?: string;
  /** One toolbar on the canvas: undo and redo, Add step, Tidy, an icon for the step list and the zoom. No Return paths. The bar keeps the rest. */
  readonly oneToolbar?: boolean;
  /** The lowest zoom a fit may pick before it crops (default 75 percent). */
  readonly fitFloor?: number;
  /** Why Save waits while one of the host's strips needs an answer first. */
  readonly saveBlocked?: string;
  /** A button on the read-only strip, for a host whose way out of the lock is off screen. */
  readonly lockAction?: ReactNode;
}
const noSelection: CanvasSelection = { kind: null, id: null };

const isTextEntry = (target: EventTarget | null) =>
  target instanceof HTMLElement && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName));

/** One version: the bar, the canvas (or the step list) with floating tools, a closable dock, live region. The canvas only gets callbacks. */
export function FlowEditable({ flow, version, barStart, barEnd, versions, panel, source = flowsSource, ...rest }: Props) {
  const Load = source.load;
  // The bar is the same element while the version loads, fails or changes: the Editor portals its editing controls into the slot.
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  return (
    <PanelErrorBoundary what="the flow editor">
      <div className="flows-editable">
        <EditorBar start={barStart} end={barEnd}><span ref={setSlot} className="flows-bar-slot" /></EditorBar>
        {rest.shell?.tabs}
        <div className="flows-editable-panel" {...(panel ? { role: 'tabpanel', id: panel.id, 'aria-labelledby': panel.labelledBy } : {})}>
        {/* The Editor stays mounted behind the Versions view, so edits and undo survive. */}
        <div className="flows-editable-data" hidden={rest.view === 'versions'}>
          <Load flow={flow} version={version}>
            {(data) => <Editor key={`${data.name}:${data.version}`} flow={flow} version={data.version} graph={data.graph} layout={data.layout} sha={data.sha256} slot={slot} source={source} {...rest} />}
          </Load>
        </div>
        {rest.view === 'versions' && versions}
        </div>
      </div>
    </PanelErrorBoundary>
  );
}

function Editor({ flow, version, graph, layout, sha, source, onDirtyChange, onSaved, onCompareNewest, readOnlyReason, view, changes, slot, shell }: Pick<Parameters<typeof useFlowEditor>[0], 'graph' | 'layout'> & Omit<Props, 'version' | 'barStart' | 'barEnd' | 'versions' | 'source'> & { readonly version: string; readonly sha: string; readonly source: EditorSource; readonly slot: HTMLElement | null }) {
  useState(clearOptionDrafts);
  const catalogueQuery = source.useCatalogue();
  const catalogue = catalogueQuery.data;
  const userId = useMe().id;
  // Positions this user placed here beat the server's, step by step.
  const [start] = useState(() => { const saved = loadLayout(userId, flow, version, new Set(graph.nodes.map((n) => n.id))); return saved ? { ...layout, ...saved } : layout; });
  const editor = useFlowEditor({ graph, layout: start, key: sha }, catalogue);
  const { state, dirty, undo, redo } = editor;
  // A host that hands this editor another sha (the workspace, on a new draft revision) redraws it: undo goes, a step that still exists stays selected.
  const { reset, select: reselect } = editor;
  useEffect(() => {
    if (sha === state.baselineKey) return;
    const was = state.selection;
    reset(graph, state.layout, sha);
    if (was.kind === 'node' && graph.nodes.some((n) => n.id === was.id)) reselect(was);
  }, [sha, graph, state, reset, reselect]);
  const { canUndo, canRedo } = editor;
  const t = messages.editor.toolbar;
  const sv = messages.editor.save;
  const readOnly = readOnlyReason !== undefined;
  // The Changes view shows the saved version through the diff: nothing in it edits.
  const inChanges = view === 'changes' && changes !== undefined;
  const inVersions = view === 'versions';
  const locked = readOnly || inChanges || inVersions;
  const shown = changes?.to ?? version;
  const pair = useVersionPair(flow, changes?.from ?? '', shown, inChanges);
  const diffed = useMemo(() => {
    const [a, b] = [pair.from.data, pair.to.data];
    if (!a || !b) return undefined;
    const { marks, merged } = diffMarks(a.graph, b.graph);
    // A removed step sits where it was saved, else where layoutFlow puts it.
    const gone: NonNullable<FlowLayout> = {};
    for (const n of merged.nodes) if (marks.nodes[n.id] === 'removed' && a.layout?.[n.id]) gone[n.id] = a.layout[n.id] ?? { x: 0, y: 0 };
    // The user's own positions for the version shown come last.
    const mine = shown === version ? state.layout : loadLayout(userId, flow, shown, new Set(merged.nodes.map((n) => n.id)));
    return { marks, merged, layout: { ...gone, ...(b.layout ?? {}), ...mine } };
  }, [pair.from.data, pair.to.data, shown, version, state.layout, userId, flow]);
  const [picked, setPicked] = useState<CanvasSelection>(noSelection);
  const [changesClosed, setChangesClosed] = useState(false);
  if (!inChanges && changesClosed) setChangesClosed(false);
  const check = source.useValidation(state.graph, !readOnly);
  const placed = placeIssues(state.graph, check.issues, check.current);
  const errors = blockingCount(check.issues);
  const saveDraft = source.useSave();
  const { push } = useToast();
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<SaveProblem | null>(null);
  /** The newest version when a save was refused for being behind it. */
  const [conflict, setConflict] = useState<{ readonly version: string; readonly sha256: string; readonly by: string; readonly createdAt: string } | null>(null);
  const { graph: draft, layout: draftLayout } = state;
  const written = useRef(state.layout);
  // Layout is kept per user in this browser: after a drag ends, a tidy, or an undo of either (an undo back to the first layout writes it too).
  useEffect(() => {
    if (state.drag !== null || state.layout === written.current) return;
    written.current = state.layout;
    saveLayout(userId, flow, version, state.layout);
  }, [state.layout, state.drag, userId, flow, version]);
  const save = async (base: { readonly version: string; readonly sha256: string } = { version, sha256: sha }) => {
    setSaving(true);
    setProblem(null);
    setConflict(null);
    try {
      const ack = await saveDraft({ flow, graph: draft, layout: draftLayout, base });
      push({ tone: 'success', title: sv.saved, body: sv.savedAs(ack.version) });
      onSaved(ack.version, base.version === version ? undefined : base.version);
    } catch (error) {
      const found = saveProblem(error);
      if (found.issues) check.report(draft, found.issues);
      if (found.kind === 'stale' && source.hostConflict === true) return;
      if (found.kind === 'stale') {
        // Read the list directly: refreshing the shared one would make this version read only under the edits.
        const newest = await request(endpoints.flows).then((list) => newestFirst(list.items.find((item) => item.name === flow)?.versions ?? [])[0], () => undefined);
        if (newest !== undefined && newest.version !== version) setConflict({ version: newest.version, sha256: newest.sha256, by: newest.by, createdAt: newest.createdAt });
      }
      setProblem(found);
    } finally {
      setSaving(false);
    }
  };
  const saveReason = inChanges ? messages.diff.editingOff : shell?.saveBlocked ?? (conflict ? sv.conflict.blocked : !dirty ? sv.unchanged : check.current && errors > 0 ? sv.blocked(errors) : undefined);
  const [asList, setAsList] = useState(false);
  const [searching, setSearching] = useState(false);
  const [showReturns, setShowReturns] = useState(false);
  const [dismissed, setDismissed] = useState<Selection | null>(null);
  const [tab, setTab] = useState<InspectorTab>('parameters');
  const [flyout, setFlyout] = useState(false);
  const [problemsOpen, setProblemsOpen] = useState(false);
  /** The Flow state section of the dock, opened from the bar's State button (Alt+S). */
  const [stateOpen, setStateOpen] = useState(false);
  const [openKey, setOpenKey] = useState<string | null>(null);
  // Said once, when a plain flow first gets a typed field (a key or a call step).
  const [engineSeen, setEngineSeen] = useState(false);
  /** An issue path Go to field is on its way to: focused once the dock shows its control. */
  const [goal, setGoal] = useState<string | null>(null);
  /** A canvas drag ended on `to`: the form on Connections takes it as the target, once. */
  const [pending, setPending] = useState<{ readonly from: string; readonly to: string } | null>(null);
  const stage = useRef<HTMLDivElement>(null);
  const main = useRef<HTMLDivElement>(null);
  const addButton = useRef<HTMLButtonElement>(null);
  // The dock is open while something is selected, or while the problems list is shown. Escape or Close panel dismisses it for that selection; any new selection (click, list row, added step) opens it again.
  const { selection } = state;
  // By what is selected, not by object: an undo makes a new object for the same step.
  const isDismissed = dismissed !== null && dismissed.kind === selection.kind && dismissed.id === selection.id;
  const issues = !readOnly && check.current ? check.issues : [];
  // A graph-only flow (schema 2) also shows the compiled graph picture, so its panel can open with no problems.
  const picture = !readOnly && graphOnly(state.graph) ? check.picture : undefined;
  const problemsShown = problemsOpen && (issues.length > 0 || Boolean(picture));
  // Once a finished check finds nothing, the list is done: a later problem must not open the dock unasked.
  if (problemsOpen && check.current && issues.length === 0 && !picture) setProblemsOpen(false);
  const warnings = issues.filter((i) => i.severity === 'warning').length;
  const dockOpen = !inChanges && ((selection.kind !== null && !isDismissed) || problemsShown || stateOpen);
  // Below this width a dock and the flyout together would cover the canvas: one at a time.
  const narrow = () => window.innerWidth < bpWide();
  const closeFlyout = () => { setFlyout(false); addButton.current?.focus(); };
  const openFlyout = () => {
    if (narrow()) { setDismissed(selection); setProblemsOpen(false); }
    setFlyout(true);
  };
  const togglePalette = () => { if (flyout) closeFlyout(); else openFlyout(); };
  const closeDock = () => {
    setDismissed(selection);
    setProblemsOpen(false);
    setStateOpen(false);
    const node = selection.kind === 'node' && selection.id !== null ? stage.current?.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(selection.id)}"] .flows-canvas-node`) : null;
    (node ?? stage.current?.querySelector<HTMLElement>('.flows-canvas') ?? main.current)?.focus();
  };
  // The deleted step's button is gone: park focus on the stage so it never falls to the page body.
  const { remove: removeSelection, select: selectInEditor } = editor;
  // A selection by the user ends the flyout: it is a transient picker.
  /** What to run once the user agrees to lose an options draft that does not pass yet. */
  const [leaving, setLeaving] = useState<{ readonly run: () => void } | null>(null);
  // Anything that can take the user off a step (select, add, undo, redo, duplicate, delete) asks first when that step has options that do not pass yet.
  const guarded = useCallback((run: () => void, always = true, to?: Selection) => {
    const here = stepOf(state.graph, state.selection);
    if (here !== null && hasUnsavedOptions(here) && (always || (to !== undefined && stepOf(state.graph, to) !== here))) { setLeaving({ run }); return; }
    run();
  }, [setLeaving, state.graph, state.selection]);
  const select = useCallback((next: Selection) => {
    guarded(() => { setFlyout(false); setDismissed(null); selectInEditor(next); }, false, next);
  }, [guarded, selectInEditor, setFlyout, setDismissed]);
  const undoAsk = useCallback(() => { guarded(undo); }, [guarded, undo]);
  const redoAsk = useCallback(() => { guarded(redo); }, [guarded, redo]);
  const remove = useCallback(() => { guarded(() => { removeSelection(); window.setTimeout(() => { main.current?.focus(); }, 0); }); }, [guarded, removeSelection]);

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
      // Read only keeps undo for positions: content edits are not possible there, so the stack holds Tidy and drags only.
      if (inChanges || inVersions || !(event.ctrlKey || event.metaKey) || event.altKey || isTextEntry(event.target)) return;
      const key = event.key.toLowerCase();
      // Nothing to undo or redo: the key does nothing, as the disabled button does (no dialog for an action that cannot run).
      if (key === 'z' && !event.shiftKey) { if (canUndo) undoAsk(); }
      else if ((key === 'z' && event.shiftKey) || key === 'y') { if (canRedo) redoAsk(); }
      else return;
      event.preventDefault();
    };
    window.addEventListener('keydown', onKey);
    return () => { window.removeEventListener('keydown', onKey); };
  }, [undoAsk, redoAsk, canUndo, canRedo, inChanges, inVersions]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (inVersions || event.key.toLowerCase() !== 'k' || !(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
      event.preventDefault();
      // Not on top of Publish, Reject or the leave confirm.
      if (document.querySelector('dialog[open]') === null) setSearching(true);
    };
    window.addEventListener('keydown', onKey);
    return () => { window.removeEventListener('keydown', onKey); };
  }, [inVersions]);

  useEffect(() => {
    if (locked) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== 'n' || event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented || isTextEntry(event.target)) return;
      // Only from the flow stage (or with nothing focused): the console header and the sidebar keep their own keys.
      if (event.target instanceof Node && event.target !== document.body && !stage.current?.contains(event.target)) return;
      // Not on top of Publish, Reject or the leave confirm.
      if (document.querySelector('dialog[open]') !== null) return;
      event.preventDefault();
      if (narrow()) { setDismissed(selection); setProblemsOpen(false); }
      setFlyout(true);
    };
    window.addEventListener('keydown', onKey);
    return () => { window.removeEventListener('keydown', onKey); };
  }, [locked, selection]);

  useEffect(() => {
    if (inChanges || inVersions) return undefined;
    const onKey = (event: KeyboardEvent) => {
      // event.code, not key: on macOS Alt+S types a letter.
      if (!event.altKey || event.ctrlKey || event.metaKey || event.code !== 'KeyS') return;
      event.preventDefault();
      if (narrow()) setFlyout(false);
      setStateOpen((on) => !on);
    };
    window.addEventListener('keydown', onKey);
    return () => { window.removeEventListener('keydown', onKey); };
  }, [inChanges, inVersions]);

  /** Go to field: open what holds the control a server path names, then focus that control. */
  const goTo = (path: string) => {
    const target = locate(path);
    if (target === null) return;
    if (target.kind === 'state') { setStateOpen(true); setOpenKey(target.key); }
    else { setTab(target.tab); select({ kind: 'node', id: target.step }); }
    setGoal(path);
  };
  useEffect(() => {
    if (goal === null) return undefined;
    // After the dock renders the step's tab or the open key: the deepest wrapper that exists for the path.
    const timer = window.setTimeout(() => {
      const parts = goal.split('.');
      let found: HTMLElement | null = null;
      for (let n = parts.length; n > 1 && found === null; n -= 1) found = stage.current?.querySelector<HTMLElement>(`.flows-dock [data-path="${CSS.escape(parts.slice(0, n).join('.'))}"]`) ?? null;
      const control = found?.matches('button, input, select, textarea') ? found : found?.querySelector<HTMLElement>('input, button, select, textarea, [tabindex]:not([tabindex="-1"])');
      control?.focus();
      setGoal(null);
    }, 0);
    return () => { window.clearTimeout(timer); };
  }, [goal]);

  const { setStart } = editor;
  const makeStart = useCallback(() => { if (selection.kind === 'node' && selection.id !== null) setStart(selection.id); }, [selection, setStart]);
  const one = shell?.oneToolbar === true;
  const listButton = one
    ? <IconButton icon="list" label={messages.editor.list.list} pressed={asList} onClick={() => { setAsList((on) => !on); }} />
    : <Button icon="list" aria-pressed={asList} onClick={() => { setAsList((on) => !on); }}>{messages.editor.list.list}</Button>;
  const undoRedo = (
    <>
      <IconButton icon="undo" label={t.tip(t.undo, 'Ctrl+Z')} disabled={inChanges || !editor.canUndo} onClick={undoAsk} />
      <IconButton icon="redo" label={t.tip(t.redo, 'Ctrl+Shift+Z')} disabled={inChanges || !editor.canRedo} onClick={redoAsk} />
    </>
  );
  const tools = (
    <>
      {one && undoRedo}
      {!locked && <Button ref={addButton} icon="plus" aria-expanded={flyout} onClick={togglePalette}>{messages.editor.palette.button}</Button>}
      {!one && listButton}
    </>
  );
  const edit = readOnly ? undefined : { updateNode: editor.updateNode, editGraph: editor.editGraph, updateEdge: editor.updateEdge, setStart: editor.setStart, remove, removeEdge: editor.removeEdge };
  const addFromFlyout = (type: string) => { guarded(() => { editor.addStep(type); closeFlyout(); }); };
  const connectFrom = (from: string, to: string) => { select({ kind: 'node', id: from }); setTab('connections'); setPending({ from, to }); };
  // The bar shows one status: the Unsaved pill or the check text. The Save reason is a tooltip on the button. Quiet check text is announced, not shown.
  const checkText = check.status === 'checking' ? sv.checking : check.status === 'failed' ? sv.checkFailed : '';
  const search = <IconButton icon="search" label={messages.editor.search.button} onClick={() => { setSearching(true); }} />;
  const middle = (
    <>
      {!one && undoRedo}
      {search}
      {/* With Unsaved also shown the bar has no room for the words: the badge keeps its icon, tooltip and spoken words. */}
      {graphOnly(state.graph) && <span className="flows-graph-only" title={`${messages.editor.flowState.graphOnly}. ${messages.editor.flowState.graphOnlyWhy}`}><Pill tone="warning" icon="branch">{dirty && !readOnly ? <span className="sr">{messages.editor.flowState.graphOnly}</span> : messages.editor.flowState.graphOnly}</Pill><span className="sr">{messages.editor.flowState.graphOnlyWhy}</span></span>}
      <button
        type="button"
        className="btn st-toggle"
        aria-pressed={stateOpen}
        aria-controls="flows-state"
        aria-keyshortcuts="Alt+S"
        onClick={() => { if (narrow()) setFlyout(false); setStateOpen((on) => !on); }}
      >
        {messages.editor.flowState.button}
        {/* The count shows only with keys and nothing unsaved: at 1250 the bar has no room for it next to Unsaved. The spoken name always has it. */}
        {Object.keys(stateOf(state.graph)).length > 0 && !(dirty && !readOnly) && <span className="cnt" aria-hidden="true">{messages.editor.flowState.count(Object.keys(stateOf(state.graph)).length, MAX_STATE_KEYS)}</span>}
        <span className="sr">{messages.editor.flowState.countSr(Object.keys(stateOf(state.graph)).length, MAX_STATE_KEYS)}</span>
      </button>
      {!readOnly && (<>
      {dirty && <Pill tone="warning">{t.dirty}</Pill>}
      <span className={!dirty ? 'sr' : 'hint'} aria-live="polite">{checkText}</span>
      {/* The announcement is its own span: a button inside a live region is announced twice. */}
      <span className="sr" aria-live="polite">{check.current ? messages.editor.problems.announce(errors > 0 ? messages.editor.problems.pill(errors) : warnings > 0 ? messages.editor.problems.warnings(warnings) : messages.editor.problems.none) : ''}</span>
      {check.current && (errors > 0 || warnings > 0
        ? <button type="button" className="flows-pill-button" aria-expanded={problemsShown} onClick={() => { if (narrow()) setFlyout(false); setProblemsOpen((on) => !on); }}><Pill tone={errors > 0 ? 'danger' : 'warning'}>{errors > 0 ? messages.editor.problems.pill(errors) : messages.editor.problems.warnings(warnings)}</Pill></button>
        : picture
          ? <button type="button" className="flows-pill-button" aria-expanded={problemsShown} onClick={() => { if (narrow()) setFlyout(false); setProblemsOpen((on) => !on); }}><Pill tone="verified">{messages.editor.problems.none}</Pill></button>
          : <Pill tone="verified">{messages.editor.problems.none}</Pill>)}
      <Button variant="primary" loading={saving} {...(saveReason !== undefined ? { disabledReason: saveReason, reasonAs: 'tooltip' as const } : {})} onClick={() => { void save(); }}>{shell?.saveLabel ?? sv.button}</Button>
      </>)}
    </>
  );
  const dockNode = dockOpen && (
    <Dock label={messages.editor.dock.label} onClose={closeDock}>
      {problemsShown && <Problems issues={issues} graph={state.graph} picture={picture} onJump={(to) => { setTab('parameters'); select(to); }} onGoTo={goTo} />}
      {stateOpen && <StatePanel graph={state.graph} edit={readOnly ? undefined : editor.editGraph} reason={readOnlyReason} openKey={openKey} onOpenKey={setOpenKey} issues={issues} />}
      {selection.kind !== null && !isDismissed && (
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
  );
  const dockSlot = shell?.dockSlot;
  const onDockOpen = shell?.onDockOpen;
  useEffect(() => { onDockOpen?.(dockOpen); }, [dockOpen, onDockOpen]);
  return (
    <div className="flows-editable-body">
      {slot !== null && !inVersions && createPortal(middle, slot)}
      <ConfirmDialog
        open={leaving !== null}
        title={messages.editor.optionsLeave.title}
        consequence={messages.editor.optionsLeave.consequence}
        confirmLabel={messages.editor.optionsLeave.confirm}
        tone="danger"
        onConfirm={() => { const next = leaving; setLeaving(null); const here = stepOf(state.graph, state.selection); if (here !== null) discardUnsavedOptions(here); next?.run(); }}
        onCancel={() => { setLeaving(null); }}
      />
      <StepSearch open={searching} onClose={() => { setSearching(false); }} graph={state.graph} catalogue={catalogue} onPick={(next) => { if (inChanges) setPicked(next); else select(next); }} />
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
              <div className="flows-stage-tools" role="group" aria-label={messages.editor.tools.label}>{tools}{one && listButton}</div>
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
                onAddFirst={locked ? undefined : openFlyout}
                onDelete={readOnly ? undefined : remove}
                onDuplicate={readOnly ? undefined : () => { guarded(editor.duplicate); }}
                onMakeStart={readOnly ? undefined : makeStart}
                // Read only, Tidy changes only this view: nothing can be saved.
                onTidy={inChanges ? undefined : () => { editor.tidy(layoutFlow(state.graph, catalogue).positions); }}
                showReturns={showReturns}
                {...(one ? {} : { onToggleReturns: () => { setShowReturns((on) => !on); } })}
                tools={inChanges ? (changesClosed ? <Button icon="list" onClick={() => { setChangesClosed(false); }}>{messages.diff.show}</Button> : undefined) : tools}
                {...(one && !inChanges ? { toolsEnd: listButton } : {})}
                fitFloor={shell?.fitFloor}
              />
            </div>
          )}
          <div className="flows-stage-float">
            {inChanges && dirty && <Strip tone="warning" icon="alert">{messages.diff.unsaved}</Strip>}
            {readOnly && !inChanges && <Strip tone="neutral" icon="lock" actions={shell?.lockAction}><b>{messages.editor.readOnly.strip}</b> {readOnlyReason}</Strip>}
            {!inChanges && conflict && (
              <Strip
                tone="warning"
                icon="alert"
                actions={
                  <>
                    <Button size="sm" onClick={() => { onCompareNewest(conflict.version); }}>{sv.conflict.see(formatVersion(conflict.version))}</Button>
                    <Button size="sm" variant="primary" loading={saving} onClick={() => { void save({ version: conflict.version, sha256: conflict.sha256 }); }}>{sv.conflict.saveMine(formatVersion(nextVersion(conflict.version)))}</Button>
                  </>
                }
              >
                {sv.conflict.title(formatVersion(conflict.version), conflict.by, timeMs(conflict.createdAt) === null ? '' : new Date(conflict.createdAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }))}
              </Strip>
            )}
            {!readOnly && !inChanges && !engineSeen && graphOnly(state.graph) && !graphOnly(state.baseline) && (
              <Strip
                tone="warning"
                icon="alert"
                actions={<Button size="sm" onClick={() => { setEngineSeen(true); }}>{messages.editor.flowState.firstKey.keep}</Button>}
              >
                <b>{messages.editor.flowState.firstKey.title}</b> {messages.editor.flowState.firstKey.body}
              </Strip>
            )}
            {typeof shell?.strips === 'function' ? shell.strips({ save, saving }) : shell?.strips}
            {problem && !conflict && (
              <Strip tone="danger" icon="alert">
                <b>{problem.title}</b> {problem.body}
                {problem.ref !== undefined && <> {sv.reference} <IdText value={problem.ref} label="reference" copy /></>}
              </Strip>
            )}
          </div>
          {!locked && <Palette query={catalogueQuery} open={flyout} onClose={closeFlyout} onLeave={(next) => { if (!addButton.current?.contains(next)) setFlyout(false); }} onAdd={addFromFlyout} />}
        </div>
        {inChanges && !changesClosed && (
          <Dock label={messages.diff.dockLabel} onClose={() => { setChangesClosed(true); }}>
            <ChangeList flow={flow} from={changes.from} to={shown} versions={changes.versions} onFrom={changes.onFrom} onPick={(id) => { setPicked({ kind: 'node', id }); }} foot={changes.foot} />
          </Dock>
        )}
        {dockSlot ? createPortal(dockNode, dockSlot) : dockNode}
      </div>
      <div className="sr" role="status" aria-live="polite">{state.notice}</div>
    </div>
  );
}
