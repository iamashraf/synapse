import { useId, useState } from 'react';
import type { FlowGraph, JsonValue } from '@/api';
import { Button, IconButton, Select } from '@/ui';
import { messages } from '../messages';
import { MAX_ROUTES, MAX_STATE_KEYS, putKey, routesOf, routesPatch, setPatch, setsOf, stateOf, type Route, type StateValue as Value, type StateVar } from './flowState';
import { issueSentence, type PathIssue } from './issueText';
import { NewKey } from './StatePanel';
import { StateValue } from './StateValue';
import './FlowState.css';

const r = messages.editor.routes;
/** The picker entry that declares a key. A key name cannot hold "+". */
const NEW = '+new';
type Node = FlowGraph['nodes'][number];

interface Props {
  readonly node: Node;
  readonly event: string;
  /** Where the connection itself goes: the fixed "Otherwise" row. */
  readonly target: string;
  readonly graph: FlowGraph;
  readonly disabled: boolean;
  /** This step's current issues: a row with one on its path shows the plain sentence. */
  readonly issues: readonly PathIssue[];
  readonly onPatch: (patch: Readonly<Record<string, JsonValue>>) => void;
  /** A key declared from a picker and its first use, as one edit. */
  readonly onDeclare: (graph: FlowGraph, notice: string) => void;
}

/** A route reads a bool as "is yes" (stored bare) or "is no" (eq: false); any other type compares with `eq`. */
const fresh = (key: string, v: StateVar, to: string): Route => (v.type === 'bool' ? { key, to } : { key, eq: v.default, to });

const setValue = (v: StateVar): Value => (v.type === 'int' && v.reducer === 'add' ? 1 : v.type === 'bool' ? true : v.default);

/** What a connection writes on its way out (`set`) and its ordered routes (`when`), as typed controls. Routes read declared keys only. */
export function SetWhen({ node, event, target, graph, disabled, issues, onPatch, onDeclare }: Props) {
  const setTitle = useId();
  const routesTitle = useId();
  const [said, setSaid] = useState('');
  /** Which picker asked for a new key: the set picker, or a route by position. */
  const [declaring, setDeclaring] = useState<'set' | number | null>(null);
  const state = stateOf(graph);
  const keys = Object.keys(state);
  const writes = setsOf(node)[event] ?? {};
  const routes = routesOf(node)[event] ?? [];
  const steps = graph.nodes.map((n) => n.id);
  const base = `steps.${node.id}`;
  const errorAt = (path: string) => issues.filter((i) => i.path === path || i.path?.startsWith(`${path}.`)).map((i) => issueSentence(i, graph));
  const putRoutes = (next: readonly Route[]) => { onPatch(routesPatch(node, event, next)); };
  const move = (from: number, to: number) => {
    const next = [...routes];
    const [moved] = next.splice(from, 1);
    if (!moved) return;
    next.splice(to, 0, moved);
    putRoutes(next);
    setSaid(r.moved(from + 1, to + 1));
    // The moved row keeps focus: its button in the new position.
    window.setTimeout(() => { document.querySelector<HTMLElement>(`[data-path="${CSS.escape(`${base}.when.${event}.${String(to)}`)}"] [aria-label="${CSS.escape((to < from ? r.up : r.down)(to + 1))}"]`)?.focus(); }, 0);
  };
  const noKeys = keys.length === 0;
  const declareOption = { value: NEW, label: keys.length >= MAX_STATE_KEYS ? r.declareFull(MAX_STATE_KEYS) : r.declare, disabled: keys.length >= MAX_STATE_KEYS };
  const closeDeclare = () => {
    const [path, label] = declaring === 'set' ? [`${base}.set.${event}`, r.setKey] : [`${base}.when.${event}.${String(declaring)}`, r.key(Number(declaring) + 1)];
    setDeclaring(null);
    window.setTimeout(() => { document.querySelector<HTMLElement>(`[data-path="${CSS.escape(path)}"] [aria-label="${CSS.escape(label)}"]`)?.focus(); }, 0);
  };
  const declare = (name: string, v: StateVar) => {
    const patch = declaring === 'set'
      ? setPatch(node, event, { ...writes, [name]: setValue(v) })
      : routesPatch(node, event, routes.map((o, i) => (i === declaring ? fresh(name, v, o.to) : o)));
    const declared = putKey(graph, null, name, v);
    onDeclare({ ...declared, nodes: declared.nodes.map((n) => (n.id === node.id ? { ...n, ...patch } : n)) }, messages.editor.flowState.added(name, keys.length + 1, MAX_STATE_KEYS));
    closeDeclare();
  };
  const newKey = <NewKey taken={new Set(keys)} full={keys.length >= MAX_STATE_KEYS} submitLabel={r.declareUse} cancelLabel={r.backToKeys} onAdd={declare} onCancel={closeDeclare} />;
  const routeReason = disabled ? undefined : noKeys ? r.noKeys : routes.length >= MAX_ROUTES ? r.full(MAX_ROUTES) : undefined;

  return (
    <>
      <div className="rt" role="group" aria-labelledby={setTitle} data-path={`${base}.set.${event}`}>
        <div className="rt-title" id={setTitle}>{r.setTitle}<span className="flows-key mono" aria-hidden="true">set</span></div>
        {Object.keys(writes).length > 0 && (
          <ul className="rt-list">
            {Object.entries(writes).map(([key, value]) => {
              const v = state[key];
              const errors = errorAt(`${base}.set.${event}.${key}`);
              return (
                <li key={key} className={`rt-row${errors.length > 0 ? ' is-error' : ''}`} data-path={`${base}.set.${event}.${key}`}>
                  <span className="rt-n" />
                  <span className="rt-sentence">
                    <span className="mono">{key}</span>
                    {v && <>{v.reducer === 'add' ? r.add : r.setTo} <StateValue v={v} value={value} label={r.setKeyLabel(key)} disabled={disabled} invalid={errors.length > 0} onChange={(next) => { onPatch(setPatch(node, event, { ...writes, [key]: next })); }} /></>}
                  </span>
                  <span className="rt-tools">{!disabled && <IconButton icon="x" label={r.removeSet(key)} onClick={() => { const { [key]: _gone, ...rest } = writes; onPatch(setPatch(node, event, rest)); }} />}</span>
                  {errors.map((e) => <span key={e} className="err">{e}</span>)}
                </li>
              );
            })}
          </ul>
        )}
        {!disabled && (
          <Select
            aria-label={r.setKey}
            value=""
            options={[{ value: '', label: r.setKey }, ...keys.map((key) => ({ value: key, label: key in writes ? r.setAlready(key) : key, disabled: key in writes })), declareOption]}
            onValueChange={(key) => { const v = state[key]; if (key === NEW) setDeclaring('set'); else if (v && !(key in writes)) onPatch(setPatch(node, event, { ...writes, [key]: setValue(v) })); }}
          />
        )}
        {declaring === 'set' && newKey}
      </div>
      <div className="rt" role="group" aria-labelledby={routesTitle} data-path={`${base}.when.${event}`}>
        <div className="rt-title" id={routesTitle}>{r.title}<span className="flows-key mono" aria-hidden="true">when</span></div>
        {routes.length > 0 && <p className="rt-hint">{r.hint}</p>}
        {routes.length > 0 && (
          <ol className="rt-list">
            {routes.map((route, n) => {
              const at = `${base}.when.${event}.${String(n)}`;
              const v = state[route.key];
              const errors = errorAt(at);
              const set = (patch: Partial<Route>) => { putRoutes(routes.map((o, i) => (i === n ? { ...o, ...patch } : o))); };
              const value: Value | undefined = v?.type === 'bool' ? route.eq ?? true : route.eq;
              return (
                <li key={`${String(n)}:${route.key}`} className={`rt-row${errors.length > 0 ? ' is-error' : ''}`} data-path={at}>
                  <span className="rt-n" aria-hidden="true">{n + 1}</span>
                  <span className="rt-sentence">
                    {r.if}
                    <span data-path={`${at}.key`}>
                      <Select
                        aria-label={r.key(n + 1)}
                        {...(disabled ? { 'aria-disabled': true as const } : {})}
                        value={route.key}
                        options={[...(v ? [] : [{ value: route.key, label: route.key }]), ...keys.map((k) => ({ value: k, label: k })), declareOption]}
                        onValueChange={(k) => { const nv = state[k]; if (disabled) return; if (k === NEW) setDeclaring(n); else if (nv && k !== route.key) putRoutes(routes.map((o, i) => (i === n ? fresh(k, nv, o.to) : o))); }}
                      />
                    </span>
                    {v && <>{r.is}<span data-path={`${at}.eq`}>
                      <StateValue
                        key={route.key}
                        v={v}
                        value={value}
                        label={r.value(n + 1)}
                        disabled={disabled}
                        invalid={errors.length > 0}
                        onChange={(next) => { if (v.type === 'bool') { const { eq: _eq, ...bare } = route; putRoutes(routes.map((o, i) => (i === n ? (next === true ? bare : { ...bare, eq: false }) : o))); } else set({ eq: next }); }}
                      />
                    </span></>}
                    {r.goTo}
                    <span data-path={`${at}.to`}>
                      <Select
                        aria-label={r.to(n + 1)}
                        {...(disabled ? { 'aria-disabled': true as const } : {})}
                        value={route.to}
                        options={[...(steps.includes(route.to) ? [] : [route.to]), ...steps].map((id) => ({ value: id, label: id }))}
                        onValueChange={(to) => { if (!disabled) set({ to }); }}
                      />
                    </span>
                  </span>
                  {!disabled && (
                    <span className="rt-tools">
                      <IconButton icon="chevron-up" label={r.up(n + 1)} {...(n === 0 ? { 'aria-disabled': true } : {})} onClick={() => { if (n > 0) move(n, n - 1); }} />
                      <IconButton icon="chevron-down" label={r.down(n + 1)} {...(n === routes.length - 1 ? { 'aria-disabled': true } : {})} onClick={() => { if (n < routes.length - 1) move(n, n + 1); }} />
                      <IconButton icon="x" label={r.remove(n + 1)} onClick={() => { putRoutes(routes.filter((_, i) => i !== n)); }} />
                    </span>
                  )}
                  {errors.map((e) => <span key={e} className="err">{e}</span>)}
                </li>
              );
            })}
          </ol>
        )}
        {typeof declaring === 'number' && newKey}
        <div className="rt-else">{r.otherwise} <b className="mono">{target}</b></div>
        {!disabled && (
          <div className="rt-foot">
            <Button size="sm" icon="plus" {...(routeReason === undefined ? {} : { disabledReason: routeReason, reasonAs: 'text' as const })} onClick={() => {
              const key = keys[0];
              const v = key === undefined ? undefined : state[key];
              if (key !== undefined && v) putRoutes([...routes, fresh(key, v, steps.find((s) => s !== target && s !== node.id) ?? target)]);
            }}>{r.addRoute}</Button>
            {routes.length > 0 && <span className="hint">{r.count(routes.length, MAX_ROUTES)}</span>}
          </div>
        )}
        <span className="sr" aria-live="polite">{said}</span>
      </div>
    </>
  );
}
