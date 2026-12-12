import { describe, expect, it } from 'vitest';
import { fixtureCatalogue, fixtureFlowVersion } from '@/api/fixtures/data';
import { lostCardV5 } from '@/api/fixtures/lostCardLine';
import { parseFlowGraph } from '@/api/schemas';
import { layoutFlow } from '../canvas';
import { initEditor, isDirty, nextSlot, reduce, same, type Action, type EditorState } from './state';

const found = fixtureFlowVersion('card-lost', 'v002');
if (!found) throw new Error('no fixture');
const type = (name: string) => fixtureCatalogue.stepTypes.find((t) => t.type === name);
const fresh = () => initEditor(found.graph, found.layout, found.sha256);
const run = (state: EditorState, ...actions: Action[]) => actions.reduce(reduce, state);
const add = (name: string, position?: { x: number; y: number }): Action => ({ type: 'addStep', stepType: type(name), typeName: name, ...(position ? { position } : {}) });
const sel = (kind: 'node' | 'edge', id: string): Action => ({ type: 'select', selection: { kind, id } });

describe('editor state', () => {
  it('refuses a 13th outcome on one step with a message', () => {
    const base = fresh();
    const ids = base.graph.nodes.map((n) => n.id);
    const from = ids[0] ?? '';
    const edges = Array.from({ length: 12 }, (_, i) => ({ from, event: `e${String(i)}`, to: ids[1] ?? from }));
    const full = { ...base, graph: { ...base.graph, edges: [...base.graph.edges.filter((e) => e.from !== from), ...edges] } };
    const s = reduce(full, { type: 'connect', from, to: ids[1] ?? from, event: 'one_more' });
    expect(s.graph).toBe(full.graph);
    expect(s.notice).toBe('A step can have 12 outcomes at most.');
  });

  it('a Tidy that changes nothing pushes no undo step', () => {
    const tidied = run(fresh(), { type: 'tidy', layout: { greet: { x: 1, y: 2 } } });
    const again = run(tidied, { type: 'tidy', layout: { greet: { x: 1, y: 2 } } });
    expect(again.past).toHaveLength(tidied.past.length);
    expect(again).toBe(tidied);
  });

  it('deletes one edge as one undo step and selects the step it left', () => {
    const edge = fresh().graph.edges[0];
    if (!edge) throw new Error('no edge');
    const id = `${edge.from}:${edge.event}:${edge.to}`;
    const s = run(fresh(), { type: 'deleteEdge', id, from: edge.from });
    expect(s.graph.edges).toHaveLength(fresh().graph.edges.length - 1);
    expect(s.selection).toEqual({ kind: 'node', id: edge.from });
    expect(s.past).toHaveLength(1);
    expect(reduce(s, { type: 'undo' }).graph.edges).toHaveLength(fresh().graph.edges.length);
  });

  it('adds a step with the smallest unused id and only required catalogue fields', () => {
    let s = run(fresh(), add('collect', { x: 5, y: 6 }));
    expect(s.graph.nodes.at(-1)).toEqual({ id: 'collect_1', type: 'collect', prompt: '', slot: '' });
    expect(s.layout['collect_1']).toEqual({ x: 5, y: 6 });
    expect(s.selection).toEqual({ kind: 'node', id: 'collect_1' });
    s = run(fresh(), add('say'), add('say'), { type: 'select', selection: { kind: 'node', id: 'say_1' } }, { type: 'deleteSelection' }, add('say'));
    expect(s.graph.nodes.filter((n) => n.type === 'say' && n.id.startsWith('say_')).map((n) => n.id)).toEqual(['say_2', 'say_1']);
  });

  it('uses the minimum for a required int and refuses an unknown type', () => {
    const s = run(fresh(), { type: 'addStep', stepType: { type: 'n', fields: [{ name: 'k', kind: 'int', required: true, min: 2 }, { name: 'o', kind: 'text', required: false }], events: { fixed: [], prefixes: [] } }, typeName: 'n' });
    expect(s.graph.nodes.at(-1)).toMatchObject({ id: 'n_1', k: 2 });
    expect(s.graph.nodes.at(-1)).not.toHaveProperty('o');
    const bad = run(fresh(), add('nope'));
    expect(bad.graph).toBe(fresh().graph);
    expect(bad.notice).toBe('Unknown step type: nope');
  });

  it('places a new step beside the selection and never on top of another', () => {
    const layout = { a: { x: 0, y: 0 }, b: { x: 320, y: 0 } };
    expect(nextSlot(layout, 'a')).toEqual({ x: 320, y: 100 });
    expect(nextSlot(layout, null)).toEqual({ x: 0, y: 100 });
    expect(nextSlot({}, null)).toEqual({ x: 0, y: 0 });
  });

  it('connects with the event it is given, and refuses one the step already uses', () => {
    let s = run(fresh(), add('say'), add('end'));
    s = run(s, { type: 'connect', from: 'say_1', to: 'end_1', event: 'done' });
    expect(s.graph.edges.at(-1)).toEqual({ from: 'say_1', event: 'done', to: 'end_1' });
    expect(s.notice).toBe('Edge added: say_1 to end_1');
    const again = run(s, { type: 'connect', from: 'say_1', to: 'end_1', event: 'done' });
    expect(again.graph).toBe(s.graph);
    expect(again.notice).toBe('This step already has an edge for done.');
    expect(again.past).toBe(s.past);
    const other = run(s, { type: 'connect', from: 'say_1', to: 'end_1', event: 'timeout' });
    expect(other.graph.edges).toHaveLength(s.graph.edges.length + 1);
  });

  it('deletes a step with its edges, and an edge alone', () => {
    let s = run(fresh(), sel('node', 'assist'), { type: 'deleteSelection' });
    expect(s.graph.nodes.some((n) => n.id === 'assist')).toBe(false);
    expect(s.graph.edges.some((e) => e.from === 'assist' || e.to === 'assist')).toBe(false);
    expect(s.layout['assist']).toBeUndefined();
    expect(s.selection.kind).toBeNull();
    const before = fresh().graph.edges.length;
    s = run(fresh(), sel('edge', 'confirm_block:yes:block'), { type: 'deleteSelection' });
    expect(s.graph.edges).toHaveLength(before - 1);
    expect(s.graph.nodes).toHaveLength(fresh().graph.nodes.length);
    expect(s.notice).toBe('Edge deleted');
  });

  it('refuses to delete the start step', () => {
    const s = run(fresh(), sel('node', found.graph.start), { type: 'deleteSelection' });
    expect(s.graph).toBe(fresh().graph);
    expect(s.notice).toMatch(/start step cannot be deleted/);
    expect(s.past).toHaveLength(0);
  });

  it('coalesces a drag into one undo step, and a drag that goes nowhere into none', () => {
    const origin = fresh().layout['greet'];
    let s = run(fresh(), { type: 'moveNode', id: 'greet', position: { x: 1, y: 1 } }, { type: 'moveNode', id: 'greet', position: { x: 2, y: 2 } }, { type: 'moveNode', id: 'greet', position: { x: 3, y: 3 } }, { type: 'commitMove' });
    expect(s.past).toHaveLength(1);
    expect(s.layout['greet']).toEqual({ x: 3, y: 3 });
    expect(isDirty(s)).toBe(false);
    s = run(s, { type: 'undo' });
    expect(s.layout['greet']).toEqual(origin);
    const idle = run(fresh(), { type: 'moveNode', id: 'greet', position: origin ?? { x: 0, y: 0 } }, { type: 'commitMove' });
    expect(idle.past).toHaveLength(0);
  });

  it('undoes and redoes, clears redo on a new edit, and caps history at 100', () => {
    let s = run(fresh(), add('say'), add('say'));
    s = run(s, { type: 'undo' });
    expect(s.graph.nodes.some((n) => n.id === 'say_2')).toBe(false);
    expect(s.notice).toBe('Undone');
    s = run(s, { type: 'redo' });
    expect(s.graph.nodes.some((n) => n.id === 'say_2')).toBe(true);
    expect(s.notice).toBe('Redone');
    s = run(s, { type: 'undo' }, add('end'));
    expect(s.future).toHaveLength(0);
    expect(run(fresh(), { type: 'undo' }).past).toHaveLength(0);
    let many = fresh();
    for (let i = 0; i < 120; i += 1) many = run(many, add('say'));
    expect(many.past).toHaveLength(100);
  });

  it('drops a selection that undo removed', () => {
    const s = run(fresh(), add('say'), { type: 'undo' });
    expect(s.selection.kind).toBeNull();
  });

  it('is dirty only when the graph differs, and clean again after undoing back', () => {
    let s = run(fresh(), { type: 'moveNode', id: 'greet', position: { x: 9, y: 9 } }, { type: 'commitMove' });
    expect(isDirty(s)).toBe(false);
    s = run(s, add('say'));
    expect(isDirty(s)).toBe(true);
    expect(isDirty(run(s, { type: 'undo' }))).toBe(false);
    expect(isDirty(run(s, { type: 'reset', graph: s.graph, layout: s.layout, key: 'new' }))).toBe(false);
    expect(same({ a: 1, b: [1, { c: 2 }] }, { b: [1, { c: 2 }], a: 1 })).toBe(true);
  });

  it('patches steps and edges without letting id or type change, and sets the start', () => {
    let s = run(fresh(), { type: 'updateNode', id: 'greet', patch: { text: 'Hi', id: 'x', type: 'end' } });
    expect(s.graph.nodes.find((n) => n.id === 'greet')).toMatchObject({ id: 'greet', type: 'say', text: 'Hi' });
    s = run(s, { type: 'updateEdge', id: 'confirm_block:yes:block', patch: { event: 'no', line: 'x-line' } });
    expect(s.graph.edges.find((e) => e.from === 'confirm_block' && e.line === 'x-line')).toMatchObject({ event: 'no', to: 'block' });
    s = run(s, { type: 'updateEdge', id: 'confirm_block:no:block', patch: { line: null } });
    expect(s.graph.edges.some((e) => e.line === 'x-line')).toBe(false);
    s = run(s, { type: 'setStart', id: 'ask_card' });
    expect(s.graph.start).toBe('ask_card');
  });

  it('clears an optional field with null, and refuses a taken event', () => {
    let s = run(fresh(), { type: 'updateNode', id: 'greet', patch: { text: null } });
    expect(s.graph.nodes.find((n) => n.id === 'greet')).toEqual({ id: 'greet', type: 'say' });
    s = run(fresh(), { type: 'connect', from: 'confirm_block', to: 'finish', event: 'unclear' });
    expect(s.graph.edges.at(-1)).toEqual({ from: 'confirm_block', event: 'unclear', to: 'finish' });
    const refused = run(s, { type: 'connect', from: 'confirm_block', to: 'blocked', event: 'unclear' });
    expect(refused.graph.edges).toHaveLength(s.graph.edges.length);
    expect(refused.notice).toMatch(/already has an edge/);
  });

  it('tidies the layout as one undo step that does not make the page dirty', () => {
    const tidy = { greet: { x: 1, y: 2 } };
    const s = run(fresh(), { type: 'tidy', layout: tidy });
    expect(s.layout).toEqual(tidy);
    expect(s.past).toHaveLength(1);
    expect(isDirty(s)).toBe(false);
    expect(run(s, { type: 'undo' }).layout).toEqual(fresh().layout);
  });

  it('duplicates the selected step under the next free id, with its fields and no edges, and selects it', () => {
    const v5 = initEditor(lostCardV5, null, 'k');
    const s = run(v5, sel('node', 'lost_card'), { type: 'duplicateSelection' });
    const copy = s.graph.nodes.at(-1);
    expect(copy).toEqual({ ...lostCardV5.nodes.find((n) => n.id === 'lost_card'), id: 'agent_1' });
    expect(s.graph.edges).toEqual(lostCardV5.edges);
    expect(s.selection).toEqual({ kind: 'node', id: 'agent_1' });
    expect(run(v5, { type: 'duplicateSelection' })).toBe(v5);
    const edge = run(v5, sel('edge', 'front:timeout:bye'));
    expect(run(edge, { type: 'duplicateSelection' })).toBe(edge);
  });

  it('a duplicate carries no set or when, which name events of edges it does not have', () => {
    const graph = { ...lostCardV5, nodes: lostCardV5.nodes.map((n) => (n.id === 'lost_card' ? { ...n, set: { done: { flag: true } }, when: { next: [{ key: 'flag', to: 'bye' }] } } : n)) } as typeof lostCardV5;
    const copy = run(initEditor(graph, null, 'k'), sel('node', 'lost_card'), { type: 'duplicateSelection' }).graph.nodes.at(-1);
    expect(copy).not.toHaveProperty('set');
    expect(copy).not.toHaveProperty('when');
  });

  it('keeps a duplicate id within the 24 characters the server takes', () => {
    const long = 'a'.repeat(23);
    const graph = { ...lostCardV5, nodes: [...lostCardV5.nodes, { id: 'x', type: long }] } as typeof lostCardV5;
    const copy = run(initEditor(graph, null, 'k'), sel('node', 'x'), { type: 'duplicateSelection' }).graph.nodes.at(-1);
    expect(copy?.id).toMatch(/^[a-z][a-z0-9_]{0,23}$/);
  });

  it('on a layout that misses steps, adds and duplicates beside what the canvas shows, not on top of it', () => {
    const v5 = initEditor(lostCardV5, null, 'k');
    const shown = layoutFlow(lostCardV5).positions;
    for (const s of [run(v5, sel('node', 'lost_card'), { type: 'duplicateSelection' }), run(v5, add('end'))]) {
      // The shown positions are kept, and the new step is clear of every card.
      for (const node of lostCardV5.nodes) expect(s.layout[node.id]).toEqual(shown[node.id]);
      const id = s.graph.nodes.at(-1)?.id ?? '';
      const at = s.layout[id];
      for (const node of lostCardV5.nodes) {
        const p = shown[node.id];
        expect(at && p && Math.abs(at.x - p.x) < 176 && Math.abs(at.y - p.y) < 64, `${id} on ${node.id}`).toBe(false);
      }
    }
  });

  it('produces a graph the contract parser accepts', () => {
    const s = run(fresh(), add('say'), add('end'), { type: 'connect', from: 'say_1', to: 'end_1', event: 'done' });
    expect(parseFlowGraph(JSON.parse(JSON.stringify(s.graph)))).toEqual(s.graph);
  });
});
