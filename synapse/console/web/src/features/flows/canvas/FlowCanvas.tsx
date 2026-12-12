import { BaseEdge, Background, BackgroundVariant, ConnectionMode, EdgeLabelRenderer, Handle, MiniMap, Position, ReactFlow, useReactFlow, useStore, type Edge, type EdgeProps, type Node, type NodeProps } from '@xyflow/react';
import { useEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactElement, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import type { Catalogue, FlowGraph, FlowLayout } from '@/api';
import { Button, cx, Icon, IconButton, stepTypeLabel, Tooltip, type IconName } from '@/ui';
import { messages } from '../messages';
import { FIT, kindOf, NODE_W, NOTE_GAP, NOTE_H, neighbour, pathMarks, startWindow, toViewModel, type Direction, type DiffMark, type DiffMarks, type PathStep } from './model';
import { toolsPlace } from './toolbar';
import { sceneOf, type Box, type PlacedAttachment, type Route, type Stub } from './routes';
import '@xyflow/react/dist/style.css';
import './FlowCanvas.css';

export interface CanvasSelection {
  readonly kind: 'node' | 'edge' | null;
  readonly id: string | null;
}

export interface CanvasIssue {
  readonly severity: 'error' | 'warning';
  readonly message: string;
}

export interface FlowCanvasProps {
  readonly graph: FlowGraph;
  readonly layout: FlowLayout;
  readonly catalogue?: Catalogue | undefined;
  /** False turns on dragging, connecting, the step toolbar and the Delete key. The canvas still holds no document state. */
  readonly readOnly: boolean;
  readonly selection: CanvasSelection;
  readonly onSelect: (selection: CanvasSelection) => void;
  /** Validation issues by node id or edge id. */
  readonly issues?: Readonly<Record<string, readonly CanvasIssue[]>>;
  readonly current?: string | undefined;
  readonly path?: readonly PathStep[] | undefined;
  /** Live while a step is dragged. */
  readonly onMoveNode?: ((id: string, position: { readonly x: number; readonly y: number }) => void) | undefined;
  /** The drag ended: one undo step. */
  readonly onMoveEnd?: (() => void) | undefined;
  /** A handle-to-handle drag, source step id to target step id. */
  readonly onConnect?: ((from: string, to: string) => void) | undefined;
  /** Delete or Backspace with focus on the canvas and something selected, or the step toolbar's Delete step. */
  readonly onDelete?: (() => void) | undefined;
  /** Draw every return curve, not only the hovered or taken ones. */
  readonly showReturns?: boolean | undefined;
  readonly onToggleReturns?: (() => void) | undefined;
  /** Tidy (or the L key): the canvas fits the new layout once it arrives. */
  readonly onTidy?: (() => void) | undefined;
  /** The step toolbar of the selected step. */
  readonly onDuplicate?: (() => void) | undefined;
  readonly onMakeStart?: (() => void) | undefined;
  /** The empty-flow card's button: add the first step. Absent when read only. */
  readonly onAddFirst?: (() => void) | undefined;
  /** Floating tools, top left, before Tidy and Return paths. */
  readonly tools?: ReactNode;
  /** After Tidy. With it the zoom controls join the same toolbar (one toolbar, the bottom edge stays free). */
  readonly toolsEnd?: ReactNode;
  /** The lowest zoom a fit may pick before it crops and opens on the start step (default FIT.minZoom). */
  readonly fitFloor?: number | undefined;
  /** The Changes view: what was added, changed or removed. The graph is the merged one; marked things get a tag, the rest dims. */
  readonly diff?: DiffMarks | undefined;
}

/** A mark, or 'same' for something the diff leaves alone. */
type Diffed = DiffMark | 'same';

interface StepTools {
  /** Where the toolbar sits: above the card (lifted past the card's own stubs) or, when something else is in the way above, below it. */
  readonly place: 'above' | 'below';
  readonly dx: number;
  readonly lift: number;
  readonly onDuplicate: (() => void) | undefined;
  readonly onDelete: (() => void) | undefined;
  readonly onMakeStart: (() => void) | undefined;
}

interface NodeData extends Record<string, unknown> {
  label: string;
  type: string;
  summary: string;
  group: string;
  icon: ReturnType<typeof kindOf>['icon'];
  start: boolean;
  current: boolean;
  visited: boolean;
  /** A hovered stub points here. */
  target: boolean;
  issues: readonly CanvasIssue[];
  editable: boolean;
  /** The one node in the Tab order; arrow keys move between the others. */
  tabStop: boolean;
  diff: Diffed | null;
  /** Relative to the node. */
  attachments: readonly (PlacedAttachment & { readonly diff: Diffed | null })[];
  tools: StepTools | null;
  /** The flow's card height (cardHeight). */
  h: number;
  /** Badges for connections into shared exits, relative to the node. */
  exits: readonly ExitData[];
  /** Under a shared exit card: how many steps leave through it. */
  note: string | null;
  select: () => void;
}

interface ExitData {
  id: string;
  box: Box;
  icon: IconName;
  group: string;
  /** Full text: where it goes and on which events. */
  name: string;
  taken: boolean;
  on: boolean;
  diff: Diffed | null;
  from: string;
  select: () => void;
}

interface RouteData extends Record<string, unknown> {
  route: Route;
  name: string;
  taken: boolean;
  selected: boolean;
  /** Leaves the selected step. */
  lit: boolean;
  editable: boolean;
  diff: Diffed | null;
  /** The icon of an icon chip (no text): where the line goes. */
  icon: IconName;
  select: () => void;
}

interface ReturnData extends Record<string, unknown> {
  stub: Stub;
  name: string;
  taken: boolean;
  selected: boolean;
  /** Points at the selected step. */
  lit: boolean;
  curve: boolean;
  editable: boolean;
  diff: Diffed | null;
  select: () => void;
  hover: (on: boolean) => void;
}

const worst = (issues: readonly CanvasIssue[]) => (issues.some((i) => i.severity === 'error') ? 'error' : 'warning');
const onEnter = (act: () => void) => (event: KeyboardEvent) => {
  if (event.key !== 'Enter' && event.key !== ' ') return;
  event.preventDefault();
  act();
};
const names = (events: readonly string[]) => events.join(', ');
const diffClass = (diff: Diffed | null) => diff && `is-${diff}`;
const diffWord = { added: messages.canvas.diff.added, changed: messages.canvas.diff.changed, removed: messages.canvas.diff.removed } as const;
const diffIcon = { added: 'plus', changed: 'sliders', removed: 'minus' } as const;
/** Text and an icon say what changed, so colour is never the only cue. */
const DiffTag = ({ diff, className }: { readonly diff: Diffed | null; readonly className: string }) => (diff === null || diff === 'same' ? null : <span className={className}><Icon name={diffIcon[diff]} size="sm" />{diffWord[diff]}</span>);
const mark = (found: DiffMark | undefined): Diffed => found ?? 'same';
/** One diff state for a bundle: all its connections added or removed, or a mix. */
const bundleDiff = (ids: readonly string[], diff: DiffMarks | undefined): Diffed | null => {
  if (!diff) return null;
  const marks = ids.map((id) => diff.edges[id]);
  if (marks.every((m) => m === 'added')) return 'added';
  if (marks.every((m) => m === 'removed')) return 'removed';
  return marks.some((m) => m !== undefined) ? 'changed' : 'same';
};

/** Dashed tethers from the card bottom to each circle, in node coordinates. Ports stay left of the last circle, so a tether keeps inside the band routing leaves clear. */
function tethers(list: readonly PlacedAttachment[], h: number): string[] {
  const last = list.at(-1)?.cx ?? NODE_W / 2;
  const [x0, x1] = [16, Math.max(16, Math.min(NODE_W - 16, last))];
  return list.map((a, i) => {
    const px = list.length > 1 ? x0 + ((x1 - x0) * i) / (list.length - 1) : Math.min(x1, Math.max(x0, a.cx));
    const top = a.cy - a.r;
    return `M${String(px)} ${String(h)} C${String(px)} ${String(h + 16)}, ${String(a.cx)} ${String(top - 16)}, ${String(a.cx)} ${String(top)}`;
  });
}

function StepNode({ data, selected }: NodeProps<Node<NodeData>>) {
  const issue = data.issues.length > 0 ? worst(data.issues) : null;
  const t = messages.canvas;
  return (
    <div className="flows-canvas-step">
      <div
        className={cx('flows-canvas-node', `flows-canvas-kind-${data.group}`, data.exits.length > 0 && `has-exits-${String(Math.ceil(data.exits.length / 2))}`, diffClass(data.diff), selected && 'is-selected', data.current && 'is-current', data.visited && 'is-path', data.target && 'is-target', issue && `has-${issue}`)}
        style={{ height: data.h }} // canvas geometry: the layout code places edges and handles by this height
        tabIndex={data.tabStop ? 0 : -1}
        role="button"
        aria-label={data.diff && data.diff !== 'same' ? t.diff.label(t.nodeLabel(data.label, stepTypeLabel(data.type)), diffWord[data.diff]) : t.nodeLabel(data.label, stepTypeLabel(data.type))}
        aria-pressed={selected}
        aria-current={data.current ? 'step' : undefined}
        title={data.label}
        onKeyDown={onEnter(data.select)}
      >
        {(['l', 'r', 't', 'b'] as const).map((id) => <Handle key={id} id={id} type={id === 'l' ? 'target' : 'source'} position={sides[id]} isConnectable={data.editable} />)}
        {data.start && <span className="flows-canvas-start">{t.start}</span>}
        <DiffTag diff={data.diff} className="flows-canvas-diff" />
        <span className="flows-canvas-icon"><Icon name={data.icon} /></span>
        <span className="flows-canvas-text">
          <span className="flows-canvas-title">{breaks(data.label)}</span>
          <span className="flows-canvas-sub">{breaks(data.summary)}</span>
        </span>
        {issue && (
          <span className="flows-canvas-badge">
            <Icon name={issue === 'error' ? 'x' : 'alert'} size="sm" />
            <span className="sr">{data.issues.map((i) => `${t.issue[i.severity]}: ${i.message}`).join('. ')}</span>
          </span>
        )}
        {data.current && <span className="flows-canvas-now">{t.now}</span>}
      </div>
      {/* Exit badges: after the card (a button inside a button is not allowed), placed over its right side. */}
      {data.exits.length > 0 && (
        <span className="flows-canvas-exits">
          {data.exits.map((e) => (
            <Tooltip key={e.id} text={e.name} side="right">
              <button
                type="button"
                className={cx('flows-canvas-exit nodrag nopan', `flows-canvas-kind-${e.group}`, diffClass(e.diff), e.taken && 'is-path', e.on && 'is-on')}
                style={{ left: e.box.x, top: e.box.y, width: e.box.w, height: e.box.h }}
                aria-label={e.diff && e.diff !== 'same' ? t.diff.label(e.name, diffWord[e.diff]) : e.name}
                tabIndex={-1}
                data-from={e.from}
                onClick={(event) => { event.stopPropagation(); e.select(); }}
              >
                <Icon name={e.icon} size="sm" />
                {e.diff && e.diff !== 'same' && <span className="flows-canvas-exit-diff"><Icon name={diffIcon[e.diff]} size="sm" /></span>}
              </button>
            </Tooltip>
          ))}
        </span>
      )}
      {data.note !== null && <span className="flows-canvas-note" style={{ top: data.h + NOTE_GAP, height: NOTE_H }}>{data.note}</span>}
      {/* After the card, so forward Tab reaches the card first; CSS keeps it above the card. */}
      {data.tools && (
        <div role="toolbar" aria-label={t.stepTools} className={cx('flows-canvas-steptools nodrag nopan', data.tools.place === 'below' && 'is-below')} style={{ left: data.tools.dx, top: data.tools.place === 'below' ? data.h + data.tools.lift : -data.tools.lift }} onClick={(event) => { event.stopPropagation(); }}>
          {data.tools.onDuplicate && <IconButton icon="copy" label={t.duplicate} onClick={data.tools.onDuplicate} />}
          {data.tools.onDelete && <IconButton icon="trash" label={t.deleteStep} onClick={data.tools.onDelete} />}
          {data.tools.onMakeStart && !data.start && <IconButton icon="flag" label={t.makeStart} onClick={data.tools.onMakeStart} />}
        </div>
      )}
      {data.attachments.length > 0 && (
        <svg className="flows-canvas-tethers" aria-hidden="true" focusable="false">
          {tethers(data.attachments, data.h).map((d, i) => <path key={data.attachments[i]?.id} d={d} />)}
        </svg>
      )}
      {data.attachments.map((a) => (
        <span key={a.id} data-step={a.step} className={cx('flows-canvas-attach', `is-${a.kind}`, a.stateChanging && 'is-state-changing', diffClass(a.diff))} style={{ left: a.cx - a.r, top: a.cy - a.r, width: 2 * a.r, height: 2 * a.r }}>
          <Icon name={a.kind === 'prompt' ? 'file' : a.kind === 'more' ? 'plus' : 'sliders'} size="sm" />
          {a.stateChanging && <span className="flows-canvas-attach-mark"><Icon name="alert" size="sm" /></span>}
          {/* As wide as its row needs for the longest word (rowOf), so the name is whole; a break chance after each underscore. */}
          <span className={cx('flows-canvas-attach-label', a.drop > 0 && 'is-dropped')} style={{ '--attach-label-w': `${String(a.labelW)}px`, '--attach-drop': `${String(a.drop)}px` } as CSSProperties}>{breaks(a.label)}</span>
          {a.stateChanging && <span className="sr">{t.attachment.changesState}</span>}
          {a.diff && a.diff !== 'same' && <span className="flows-canvas-attach-diff"><Icon name={diffIcon[a.diff]} size="sm" /><span className="sr">{diffWord[a.diff]}</span></span>}
        </span>
      ))}
    </div>
  );
}

const sides = { l: Position.Left, r: Position.Right, t: Position.Top, b: Position.Bottom } as const;
const handlesOf = (h: number) => [
  // Edges end on 'l'. It is a target so the first render (before the store has the loose mode) finds it too.
  { id: 'l', type: 'target' as const, position: Position.Left, x: 0, y: h / 2, width: 1, height: 1 },
  { id: 'r', type: 'source' as const, position: Position.Right, x: NODE_W, y: h / 2, width: 1, height: 1 },
  { id: 't', type: 'source' as const, position: Position.Top, x: NODE_W / 2, y: 0, width: 1, height: 1 },
  { id: 'b', type: 'source' as const, position: Position.Bottom, x: NODE_W / 2, y: h, width: 1, height: 1 },
];

const centre = (box: Box) => `translate(-50%, -50%) translate(${String(box.x + box.w / 2)}px, ${String(box.y + box.h / 2)}px)`;

/** One drawn bundle: our own path from the layout model, and its chip. */
function RouteEdge({ data, markerEnd }: EdgeProps<Edge<RouteData>>) {
  if (!data) return null;
  const { route } = data;
  const on = data.taken || data.selected || data.lit;
  return (
    <>
      <BaseEdge path={route.path} {...(markerEnd === undefined ? {} : { markerEnd })} className={cx('flows-canvas-edge', route.bundle.fallback && 'is-fallback', diffClass(data.diff), data.taken && 'is-path', (data.selected || data.lit) && 'is-selected')} interactionWidth={12} />
      <EdgeLabelRenderer>
        {withTip(route.chipText === names(route.bundle.events) ? null : names(route.bundle.events), (
          <span
            className={cx('flows-canvas-edge-label nodrag nopan', route.chipText === '' && 'is-icon', diffClass(data.diff), data.taken && 'is-path', data.selected && 'is-selected', on && 'is-on')}
            style={{ transform: centre(route.chip), width: route.chip.w }}
            onClick={data.select}
            role="button"
            // Not a Tab stop (the canvas is one): Tab from a card walks its own chips and badges (FlowCanvas onKeyDown).
            tabIndex={-1}
            data-from={route.bundle.from}
            aria-label={data.name}
            {...(data.editable ? { 'aria-pressed': data.selected } : {})}
            onKeyDown={onEnter(data.select)}
          >
            {data.diff && data.diff !== 'same' && <Icon name={diffIcon[data.diff]} size="sm" />}
            {route.chipText === '' ? <Icon name={data.icon} size="sm" /> : route.chipText}
            {route.says && <Icon name="message" size="sm" />}
            {data.diff && data.diff !== 'same' && <span className="sr">{diffWord[data.diff]}</span>}
          </span>
        ))}
      </EdgeLabelRenderer>
    </>
  );
}

/** Ways back: a stub by its source, or one counted chip above an AI step; the dashed curves back only while shown, hovered or taken. */
function ReturnEdge({ data }: EdgeProps<Edge<ReturnData>>) {
  if (!data) return null;
  const { stub } = data;
  const counted = stub.above;
  const full = stub.bundles.map((b) => `${b.to} (${names(b.events)})`).join('; ');
  return (
    <>
      {data.curve && stub.curves.map((curve, i) => <BaseEdge key={stub.bundles[i]?.id} path={curve} className={cx('flows-canvas-return', diffClass(data.diff), data.taken && 'is-path')} interactionWidth={0} />)}
      <EdgeLabelRenderer>
        {withTip(counted ? full : stub.text, (
          <span
            className={cx('flows-canvas-stub nodrag nopan', counted && 'is-count', diffClass(data.diff), stub.above && 'is-above', (data.lit || data.selected) && 'is-on', data.taken && 'is-path')}
            style={{ transform: `translate(${String(stub.box.x)}px, ${String(stub.box.y)}px)`, width: stub.box.w }}
            onClick={data.select}
            onMouseEnter={() => { data.hover(true); }}
            onMouseLeave={() => { data.hover(false); }}
            onFocus={() => { data.hover(true); }}
            onBlur={() => { data.hover(false); }}
            role="button"
            tabIndex={-1}
            data-from={stub.from}
            aria-label={data.name}
            {...(data.editable ? { 'aria-pressed': data.selected } : {})}
            onKeyDown={onEnter(data.select)}
          >
            <Icon name="undo" size="sm" />
            {counted ? <b>{stub.text}</b> : <><b>{stub.bundles[0]?.to}</b> {stub.text.slice((stub.bundles[0]?.to.length ?? 0) + 1)}</>}
            {data.diff && data.diff !== 'same' && <><Icon name={diffIcon[data.diff]} size="sm" /><span className="sr">{diffWord[data.diff]}</span></>}
          </span>
        ))}
      </EdgeLabelRenderer>
    </>
  );
}

/** The house tooltip (hover and focus, Escape closes) around a chip, or the chip alone when it already shows all its text. */
const withTip = (text: string | null, chip: ReactElement<{ 'aria-describedby'?: string }>) => (text === null ? chip : <Tooltip text={text}>{chip}</Tooltip>);

/** Text with a break chance after each underscore, so a snake_case name wraps between its words. */
const breaks = (text: string): ReactNode => text.split(/(?<=_)/).flatMap((part, i) => (i === 0 ? [part] : [<wbr key={i} />, part]));

const TABBABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]';

/**
 * Tab from a focused card walks that step's own chips, ways back and exit badges (each is tabIndex -1, so the canvas stays one
 * Tab stop), then leaves to whatever follows the card; Shift+Tab walks back to the card. True when it moved focus itself.
 */
function walk(root: HTMLElement, at: HTMLElement, back: boolean): boolean {
  const card = at.classList.contains('flows-canvas-node') ? at : null;
  const step = card ? card.closest('.react-flow__node')?.getAttribute('data-id') : at.getAttribute('data-from');
  if (!step) return false;
  const home = card ?? root.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(step)}"] .flows-canvas-node`);
  if (!home) return false;
  const seq = [home, ...root.querySelectorAll<HTMLElement>(`[data-from="${CSS.escape(step)}"]`)];
  const i = seq.indexOf(at);
  const next = back ? i - 1 : i + 1;
  if (i < 0 || (next < 0) || (i === 0 && seq.length === 1)) return false;
  if (next < seq.length) { seq[next]?.focus(); return true; }
  // Past the last one: to the first Tab stop after the card, as Tab from the card alone would go.
  const after = [...document.querySelectorAll<HTMLElement>(TABBABLE)].find((el) => el.tabIndex >= 0 && !seq.includes(el) && (home.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0 && !home.contains(el));
  if (!after) return false;
  after.focus();
  return true;
}

/** One key per stub: a counted chip stands for all its step's ways back. */
const stubKey = (stub: Stub) => (stub.above ? `${stub.from}<back` : (stub.bundles[0]?.id ?? stub.from));
/** An icon chip shows where its line goes: a handoff for an AI step, else the target's kind. */
const chipIcon = (type: string): IconName => (type === 'agent' ? 'repeat' : kindOf(type).icon);

const nodeTypes = { step: StepNode };
const edgeTypes = { route: RouteEdge, return: ReturnEdge };

const arrows: Readonly<Record<string, Direction>> = { ArrowRight: 'right', ArrowLeft: 'left', ArrowUp: 'up', ArrowDown: 'down' };

/** The overview map's size and its gap to the canvas edge, in px at the default text size: each is times the reader's text scale. */
const NO_ISSUES: Readonly<Record<string, readonly CanvasIssue[]>> = {};
const NO_PATH: readonly PathStep[] = [];
const MINIMAP = { w: 132, h: 64, margin: 12 } as const;


interface ViewProps {
  readonly bounds: Box;
  readonly start: { readonly x: number; readonly y: number } | undefined;
  readonly selected: { readonly id: string; readonly x: number; readonly y: number } | undefined;
  /** Bumped to ask for a fit (Tidy, the 0 key, a new read-only graph). */
  readonly fits: number;
  /** False once the user pans or zooms; a resize then only keeps the selection in view. */
  readonly fitted: { readonly get: () => boolean; readonly set: (on: boolean) => void };
  /** Where the zoom controls go; none leaves them floating bottom left. */
  readonly zoomSlot: HTMLElement | null;
  readonly floor: number | undefined;
  /** The reader's text scale: every zoom is times it, so larger text grows the whole canvas. */
  readonly scale: number;
  /** The flow's card height. */
  readonly cardH: number;
}

/** The reader's text size over the browser default (16 px): 2 at 200 percent; 1 when it cannot be read (tests). */
const textScale = (): number => parseFloat(getComputedStyle(document.documentElement).fontSize) / 16 || 1;

/** Fit, zoom controls, the zoom readout and the overview map. Inside ReactFlow for its store. */
function View({ bounds, start, selected, fits, fitted, zoomSlot, floor, scale, cardH }: ViewProps) {
  const flow = useReactFlow();
  const width = useStore((state) => state.width);
  const height = useStore((state) => state.height);
  const zoom = useStore((state) => state.transform[2]);
  // The overview shows only when the scene does not fit at the current zoom.
  const over = bounds.w * zoom > width || bounds.h * zoom > height;
  const fit = () => {
    const v = startWindow(bounds, start, width, height, floor, scale);
    void flow.setViewport({ x: v.x, y: v.y, zoom: v.zoom }, { duration: 0 });
    fitted.set(true);
  };
  // On a resize after the user moved the view: pan just enough to keep the selected step in view.
  const keep = () => {
    if (!selected) return;
    const { x, y, zoom: z } = flow.getViewport();
    const pad = FIT.padding;
    // The overview map sits bottom right: keep the step above it.
    const below = over ? (MINIMAP.h + 2 * MINIMAP.margin) * scale : pad;
    const shift = (lo: number, hi: number, size: number, end: number) => (lo < pad ? pad - lo : hi > size - end ? Math.max(size - end - hi, pad - lo) : 0);
    const dx = shift(selected.x * z + x, (selected.x + NODE_W) * z + x, width, pad);
    const dy = shift(selected.y * z + y, (selected.y + cardH) * z + y, height, below);
    if (dx !== 0 || dy !== 0) void flow.setViewport({ x: x + dx, y: y + dy, zoom: z }, { duration: 0 });
  };
  const latest = useRef({ fit, keep });
  useEffect(() => { latest.current = { fit, keep }; });
  const sized = width > 0 && height > 0;
  // Load and every request fit (the scene bounds are known before xyflow measures anything); size changes go through the next effect.
  useEffect(() => {
    if (sized) latest.current.fit();
  }, [sized, fits]);
  useEffect(() => {
    if (!sized) return;
    if (fitted.get()) latest.current.fit();
    else latest.current.keep();
  }, [width, height, sized, fitted]);
  // A newly selected step (an added or duplicated one may land off screen) is panned into view, and above the overview map once it shows.
  // Keyed on the id, so dragging the selected step never pans the view.
  const selectedId = selected?.id;
  useEffect(() => {
    if (sized && selectedId !== undefined) latest.current.keep();
  }, [selectedId, sized, over]);
  const moved = (act: () => Promise<boolean>) => () => { fitted.set(false); void act(); };
  const t = messages.canvas;
  const controls = (
    <>
      <IconButton icon="minus" label={t.zoomOut} onClick={moved(() => flow.zoomOut({ duration: 0 }))} />
      <span className="flows-canvas-zoom" aria-live="off">{t.zoomValue(Math.round((zoom / scale) * 100))}</span>
      <IconButton icon="plus" label={t.zoomIn} onClick={moved(() => flow.zoomIn({ duration: 0 }))} />
      <IconButton icon="fit" label={t.fit} onClick={fit} />
    </>
  );
  return (
    <>
      {zoomSlot ? createPortal(<div className="flows-canvas-zoomgroup" role="group" aria-label={t.zoom}>{controls}</div>, zoomSlot) : <div className="flows-canvas-float is-zoom" role="toolbar" aria-label={t.zoom}>{controls}</div>}
      {over && <MiniMap className="flows-canvas-minimap" style={{ width: MINIMAP.w * scale, height: MINIMAP.h * scale, margin: MINIMAP.margin * scale }} ariaLabel={t.overview} pannable nodeClassName="flows-canvas-minimap-node" nodeBorderRadius={2} />}
    </>
  );
}

/** The only component that talks to xyflow. Zoom and fit never animate, so reduced motion is honoured by default. */
export function FlowCanvas({ graph, layout, catalogue, readOnly, selection, onSelect, issues = NO_ISSUES, current, path = NO_PATH, onMoveNode, onMoveEnd, onConnect, onDelete, showReturns = false, onToggleReturns, onTidy, onDuplicate, onMakeStart, onAddFirst, tools, toolsEnd, fitFloor, diff }: FlowCanvasProps) {
  const [zoomSlot, setZoomSlot] = useState<HTMLElement | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const [fits, setFits] = useState(0);
  const isFitted = useRef(true);
  const moveFrom = useRef<{ readonly x: number; readonly y: number; readonly zoom: number } | null>(null);
  const fitted = useMemo(() => ({ get: () => isFitted.current, set: (on: boolean) => { isFitted.current = on; } }), []);
  // A read-only canvas gets a new graph only when another version is shown (or another comparison): fit that. An edited graph never refits.
  const [shown, setShown] = useState(graph);
  if (readOnly && shown !== graph) {
    setShown(graph);
    setFits((n) => n + 1);
  }
  const { model, scene } = useMemo(() => {
    const model = toViewModel(graph, layout, catalogue);
    const positions = Object.fromEntries(model.nodes.map((n) => [n.id, { x: n.x, y: n.y }]));
    return { model, scene: sceneOf(graph, positions, catalogue) };
  }, [graph, layout, catalogue]);
  const { nodes, edges } = useMemo(() => {
    // Exactly one node is tabbable: the selected one, else the current step, else the start.
    const known = (id: string | null | undefined) => model.nodes.some((n) => n.id === id);
    const tabStop = [selection.kind === 'node' ? selection.id : null, current, graph.start].find(known) ?? model.nodes[0]?.id;
    const marks = pathMarks(model.edges, path);
    const picked = selection.kind === 'node' ? selection.id : null;
    const hoveredTo = new Set(scene.stubs.find((s) => stubKey(s) === hovered)?.bundles.map((b) => b.to) ?? []);
    const typeOf = new Map(graph.nodes.map((n) => [n.id, n.type]));
    const notes = new Map(scene.notes.map((note) => [note.step, note.sources]));
    const edgeSelected = (ids: readonly string[]) => selection.kind === 'edge' && selection.id !== null && ids.includes(selection.id);
    const taken = (ids: readonly string[]) => ids.some((id) => marks.edges.has(id));
    const pick = (id: string | undefined) => () => { if (id !== undefined) onSelect({ kind: 'edge', id }); };
    return {
      nodes: model.nodes.map<Node<NodeData>>((n) => {
        const attachments = scene.attachments.filter((a) => a.step === n.id).map((a) => ({ ...a, cx: a.cx - n.x, cy: a.cy - n.y, diff: diff ? mark(diff.attachments[a.id]) : null }));
        const isPicked = picked === n.id;
        const tools = isPicked && !readOnly ? toolsPlace(n, scene, model.nodes, attachments.length > 0) : null;
        // C1c: an AI step's node box takes its attachment row; the box itself lets clicks through, the card and circles do not.
        const note = notes.get(n.id);
        const h = scene.cardH;
        const height = attachments.length > 0 ? h + Math.max(...attachments.map((a) => a.below)) : note === undefined ? h : h + NOTE_GAP + NOTE_H;
        const exits = scene.exits.filter((e) => e.bundle.from === n.id).map<ExitData>((e) => {
          const kind = kindOf(typeOf.get(e.bundle.to) ?? '');
          return {
            id: e.bundle.id, box: { ...e.box, x: e.box.x - n.x, y: e.box.y - n.y }, icon: kind.icon, group: kind.group,
            name: messages.canvas.exitLabel(e.bundle.to, names(e.bundle.events)), taken: taken(e.bundle.edgeIds), on: edgeSelected(e.bundle.edgeIds) || picked === e.bundle.from,
            diff: bundleDiff(e.bundle.edgeIds, diff), from: n.id, select: pick(e.bundle.edgeIds[0]),
          };
        });
        return {
          id: n.id,
          type: 'step',
          position: { x: n.x, y: n.y },
          width: NODE_W,
          height,
          // The size is fixed, so it is given as measured: a controlled node is then draggable without onNodesChange.
          measured: { width: NODE_W, height },
          style: { pointerEvents: 'none' },
          handles: handlesOf(h),
          focusable: false,
          selected: isPicked,
          data: {
            diff: diff ? mark(diff.nodes[n.id]) : null,
            h, label: n.label, type: n.type, summary: n.summary, ...kindOf(n.type), exits, note: note === undefined ? null : messages.canvas.exitNote(note),
            start: n.id === graph.start, current: n.id === current, visited: marks.nodes.has(n.id), target: hoveredTo.has(n.id),
            issues: issues[n.id] ?? [], editable: !readOnly, tabStop: n.id === tabStop, attachments,
            tools: tools ? { ...tools, onDuplicate, onDelete, onMakeStart } : null,
            select: () => { onSelect({ kind: 'node', id: n.id }); },
          },
        };
      }),
      edges: [
        ...scene.routes.map<Edge<RouteData>>((route) => {
          const { bundle } = route;
          const on = taken(bundle.edgeIds);
          return {
            id: bundle.id, source: bundle.from, target: bundle.to, sourceHandle: 'r', targetHandle: 'l', type: 'route', focusable: false,
            markerEnd: { type: 'arrowclosed' as const, width: 14, height: 14, color: on || picked === bundle.from || edgeSelected(bundle.edgeIds) ? 'var(--accent)' : 'var(--text-3)' },
            data: {
              route, diff: bundleDiff(bundle.edgeIds, diff), name: messages.canvas.edgeLabel(names(bundle.events)), taken: on, selected: edgeSelected(bundle.edgeIds), lit: picked === bundle.from, editable: !readOnly,
              icon: chipIcon(typeOf.get(bundle.to) ?? ''), select: pick(bundle.edgeIds[0]),
            },
          };
        }),
        ...scene.stubs.map<Edge<ReturnData>>((stub) => {
          const ids = stub.bundles.flatMap((b) => b.edgeIds);
          const on = taken(ids);
          const key = stubKey(stub);
          const first = stub.bundles[0];
          const list = stub.bundles.map((b) => `${b.to} (${names(b.events)})`).join('; ');
          return {
            id: key, source: stub.from, target: first?.to ?? stub.from, sourceHandle: 'r', targetHandle: 'l', type: 'return', focusable: false,
            data: {
              stub, diff: bundleDiff(ids, diff),
              name: stub.above ? messages.canvas.returnsLabel(stub.bundles.length, list) : messages.canvas.returnLabel(first?.to ?? '', names(first?.events ?? [])),
              taken: on, selected: edgeSelected(ids), lit: stub.bundles.some((b) => picked === b.to),
              curve: showReturns || on || hovered === key, editable: !readOnly, select: pick(ids[0]),
              hover: (h: boolean) => { setHovered((was) => (h ? key : was === key ? null : was)); },
            },
          };
        }),
      ],
    };
  }, [model, scene, graph.start, readOnly, selection, onSelect, issues, current, path, hovered, showReturns, onDuplicate, onDelete, onMakeStart, diff, graph.nodes]);

  const startAt = model.nodes.find((n) => n.id === graph.start) ?? model.nodes[0];
  const selectedAt = selection.kind === 'node' ? model.nodes.find((n) => n.id === selection.id) : undefined;
  const tidy = onTidy && (() => { onTidy(); setFits((n) => n + 1); });
  const t = messages.canvas;
  const scale = textScale();
  const hasTools = tools !== undefined || toolsEnd !== undefined || tidy !== undefined || onToggleReturns !== undefined;
  return (
    <div
      ref={root}
      className="flows-canvas"
      style={{ '--canvas-u': 1 / scale } as CSSProperties}
      role="group"
      tabIndex={-1}
      aria-label={t.label}
      onKeyDown={(event) => {
        if (event.key === 'Tab' && !event.ctrlKey && !event.metaKey && !event.altKey && event.target instanceof HTMLElement && root.current && walk(root.current, event.target, event.shiftKey)) {
          event.preventDefault();
          return;
        }
        if (event.target instanceof HTMLElement && event.target.classList.contains('flows-canvas-node')) {
          if (event.key === 'Escape') { root.current?.focus(); return; }
          const direction = arrows[event.key];
          const from = event.target.closest('.react-flow__node')?.getAttribute('data-id');
          if (direction && from) {
            event.preventDefault();
            const to = neighbour(model, from, direction, new Set(scene.notes.map((note) => note.step)));
            if (to !== undefined) root.current?.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(to)}"] .flows-canvas-node`)?.focus();
            return;
          }
        }
        // Shortcuts belong to the canvas, its cards, chips and stubs (a clicked chip or stub keeps focus), never to the tools or toolbars inside it.
        const own = event.target === root.current || (event.target instanceof HTMLElement && event.target.closest('.flows-canvas-node, .flows-canvas-edge-label, .flows-canvas-stub, .flows-canvas-exit') !== null);
        if (!own || event.ctrlKey || event.metaKey || event.altKey) return;
        if (event.key === '0') { event.preventDefault(); setFits((n) => n + 1); return; }
        if ((event.key === 'l' || event.key === 'L') && tidy) { event.preventDefault(); tidy(); return; }
        if (readOnly || !onDelete || selection.kind === null) return;
        if (event.key !== 'Delete' && event.key !== 'Backspace') return;
        event.preventDefault();
        onDelete();
      }}
    >
      {/* First in the DOM so Tab reaches the tools before the cards. */}
      {hasTools && (
        <div className="flows-canvas-float is-tools" role="group" aria-label={t.tools}>
          {tools}
          {tidy && <Button variant="quiet" icon="layout" aria-keyshortcuts="L" onClick={tidy}>{t.tidy}<kbd>L</kbd></Button>}
          {onToggleReturns && <Button variant="quiet" icon="undo" aria-pressed={showReturns} onClick={onToggleReturns}>{t.returns}</Button>}
          {toolsEnd}
          {toolsEnd !== undefined && <span ref={setZoomSlot} className="flows-canvas-zoomslot" />}
        </div>
      )}
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        nodesDraggable={!readOnly}
        nodesConnectable={!readOnly}
        connectionMode={ConnectionMode.Loose}
        onNodeDrag={(_, node) => { onMoveNode?.(node.id, node.position); }}
        onNodeDragStop={(_, node) => {
          onMoveNode?.(node.id, node.position);
          onMoveEnd?.();
        }}
        onConnect={(connection) => { onConnect?.(connection.source, connection.target); }}
        elementsSelectable={false}
        // Also what gives the node wrappers and edges pointer events when nothing is draggable or selectable.
        onNodeClick={(_, node) => { onSelect({ kind: 'node', id: node.id }); }}
        onEdgeClick={(_, edge) => { edge.data?.select(); }}
        // Only a real pan or zoom by the user (an event, and the view changed) stops resizes from refitting.
        onMoveStart={(_, viewport) => { moveFrom.current = viewport; }}
        onMoveEnd={(event, viewport) => {
          const from = moveFrom.current;
          if (event && (from?.x !== viewport.x || from.y !== viewport.y || from.zoom !== viewport.zoom)) fitted.set(false);
        }}
        disableKeyboardA11y
        deleteKeyCode={null}
        minZoom={0.3 * scale}
        maxZoom={1.6 * scale}
        elevateNodesOnSelect={false}
        // The owner chose to hide the xyflow attribution on 2026-11-13.
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={16} size={1} />
        <View bounds={scene.bounds} start={startAt} selected={selectedAt} fits={fits} fitted={fitted} zoomSlot={zoomSlot} floor={fitFloor} scale={scale} cardH={scene.cardH} />
      </ReactFlow>
      {model.nodes.length === 0 && (
        <div className="flows-canvas-empty">
          <p>{t.empty}</p>
          {onAddFirst && <Button variant="primary" icon="plus" onClick={onAddFirst}>{t.addFirst}</Button>}
        </div>
      )}
    </div>
  );
}
