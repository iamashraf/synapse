import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import type { FlowGraph } from '@/api';
import { Button, ConfirmDialog, EmptyState, Icon, Segmented } from '@/ui';
import { messages } from '../messages';
import { ChipsField } from './ChipsField';
import {
  MAX_STATE_KEYS, MAX_VALUES, REDUCERS, SYSTEM_KEYS, TYPES, dropKey, keyUses, labelOk, nameProblem, putKey, reducerFits, retype, stateOf, type KeyUse, type StateVar,
} from './flowState';
import { issueSentence, type PathIssue } from './issueText';
import { StateValue } from './StateValue';
import './FlowState.css';

const m = messages.editor.flowState;
type Edit = (graph: FlowGraph, notice: string | null) => void;

interface Props {
  readonly graph: FlowGraph;
  /** Absent when read only. */
  readonly edit: Edit | undefined;
  /** Why the panel is read only. */
  readonly reason: string | undefined;
  /** The key shown open; Go to field opens one from outside. */
  readonly openKey: string | null;
  readonly onOpenKey: (key: string | null) => void;
  /** The current check's issues: a key with one on a `state.<key>` path is marked. */
  readonly issues: readonly PathIssue[];
}

const shownValue = (v: StateVar) => (v.type === 'bool' ? (v.default === true ? m.yes : m.no).toLowerCase() : String(v.default));
const meta = (v: StateVar) => [m.types[v.type], shownValue(v), m.reducerMeta[v.reducer]].filter((x) => x !== '').join(' · ');
const placeOf = (u: KeyUse) => (u.kind === 'set' ? m.use.set(u.step, u.event ?? '') : u.kind === 'when' ? m.use.when(u.step, u.event ?? '') : m.use.carry(u.step, u.flow ?? ''));

/** A wrapper Go to field finds by the server's issue path. */
const At = ({ path, children }: { readonly path: string; readonly children: ReactNode }) => <div data-path={path}>{children}</div>;

/** The Flow state section of the dock: declare, edit and delete typed keys. Every rule is checked here before the server. */
export function StatePanel({ graph, edit, reason, openKey, onOpenKey, issues }: Props) {
  const keys = stateOf(graph);
  const names = Object.keys(keys);
  const [adding, setAdding] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);
  const rows = useRef(new Map<string, HTMLButtonElement>());
  const addButton = useRef<HTMLButtonElement>(null);
  const reasonId = useId();
  const full = names.length >= MAX_STATE_KEYS;
  const readOnly = edit === undefined;
  const bad = new Set(issues.flatMap((i) => (i.path?.startsWith('state.') ? [i.path.split('.')[1] ?? ''] : [])));
  const close = (name: string) => { onOpenKey(null); rows.current.get(name)?.focus(); };
  const remove = (name: string) => {
    setDeleting(null);
    onOpenKey(null);
    edit?.(dropKey(graph, name), m.removed(name));
    window.setTimeout(() => { (addButton.current ?? rows.current.values().next().value)?.focus(); }, 0);
  };
  const addKey = edit && !adding && (
    <div className="st-actions">
      <Button ref={addButton} size="sm" icon="plus" {...(full ? { disabledReason: m.full(MAX_STATE_KEYS), reasonAs: 'text' as const } : {})} onClick={() => { setAdding(true); }}>{m.addKey}</Button>
    </div>
  );

  return (
    <section className="st" aria-labelledby="flows-state-title" id="flows-state">
      <div className="st-head"><h3 id="flows-state-title">{m.title}</h3><span className="st-count">{m.keys(names.length, MAX_STATE_KEYS)}</span></div>
      {readOnly && reason !== undefined && <p className="flows-inspector-reason" id={reasonId}><Icon name="lock" size="sm" /> {reason}</p>}
      {names.length === 0 && !adding
        ? <EmptyState title={m.empty.title} action={edit && <Button ref={addButton} size="sm" icon="plus" onClick={() => { setAdding(true); }}>{m.addKey}</Button>}>{m.empty.body}</EmptyState>
        : <p className="hint">{m.intro}</p>}
      {names.length > 0 && (
        <ul className="st-list" aria-label={m.listLabel}>
          {names.map((name) => {
            const v = keys[name];
            if (!v) return null;
            const open = openKey === name;
            const editId = `flows-state-key-${name}`;
            return (
              <li key={name} className={`st-key${open ? ' is-open' : ''}${bad.has(name) ? ' is-error' : ''}`}>
                <button
                  type="button"
                  className="st-sum"
                  ref={(el) => { if (el) rows.current.set(name, el); else rows.current.delete(name); }}
                  aria-expanded={open}
                  aria-controls={editId}
                  title={name}
                  {...(readOnly && reason !== undefined ? { 'aria-describedby': reasonId } : {})}
                  onClick={() => { onOpenKey(open ? null : name); }}
                >
                  <span className="name">{name}</span>
                  <span className={`meta${bad.has(name) ? ' t-bad' : ''}`}>{bad.has(name) && <Icon name="x" size="sm" />}{meta(v)}</span>
                  <Icon name={open ? 'chevron-down' : 'chevron-right'} size="sm" />
                </button>
                {open && (
                  <KeyEditor
                    id={editId}
                    graph={graph}
                    name={name}
                    v={v}
                    taken={new Set(names.filter((n) => n !== name))}
                    edit={edit}
                    issues={issues}
                    onRenamed={onOpenKey}
                    onClose={() => { close(name); }}
                    onDelete={() => { if (keyUses(graph, name).length === 0) remove(name); else setDeleting(name); }}
                  />
                )}
              </li>
            );
          })}
        </ul>
      )}
      {adding && edit && (
        <NewKey
          taken={new Set(names)}
          full={full}
          onAdd={(name, v) => { setAdding(false); edit(putKey(graph, null, name, v), m.added(name, names.length + 1, MAX_STATE_KEYS)); window.setTimeout(() => { addButton.current?.focus(); }, 0); }}
          onCancel={() => { setAdding(false); window.setTimeout(() => { addButton.current?.focus(); }, 0); }}
        />
      )}
      {names.length > 0 && addKey}
      <ConfirmDialog
        open={deleting !== null}
        title={m.confirmTitle(deleting ?? '')}
        consequence={<>
          {m.confirmBody(deleting === null ? 0 : keyUses(graph, deleting).length)}
          <ul className="st-uses">{deleting !== null && keyUses(graph, deleting).map((u) => <li key={u.path}>{placeOf(u)}</li>)}</ul>
        </>}
        confirmLabel={m.confirmLabel}
        tone="danger"
        onConfirm={() => { if (deleting !== null) remove(deleting); }}
        onCancel={() => { const name = deleting; setDeleting(null); if (name !== null) rows.current.get(name)?.focus(); }}
      />
    </section>
  );
}

interface FieldsProps {
  readonly v: StateVar;
  /** The issue path prefix, `state.<key>`, for Go to field. */
  readonly path: string;
  readonly disabled: boolean;
  readonly onVar: (v: StateVar, retyped: boolean) => void;
  /** Server sentences by field (`type`, `default`, `values`, `reducer`). */
  readonly errors?: Readonly<Partial<Record<string, string>>>;
}

/** Type, values, starts as and reducer: the parts a new key and an open key share. */
function KeyFields({ v, path, disabled, onVar, errors = {} }: FieldsProps) {
  const ids = { values: useId(), add: useId(), latch: useId(), valuesErr: useId() };
  const [valuesError, setValuesError] = useState<string>();
  const setValues = (list: readonly string[]) => {
    const wrong = list.find((x) => !labelOk(x));
    const problem = wrong !== undefined ? m.value.label : list.length > MAX_VALUES ? m.value.tooMany : undefined;
    setValuesError(problem);
    if (problem !== undefined) return;
    const start = typeof v.default === 'string' && list.includes(v.default) ? v.default : (list[0] ?? '');
    onVar({ ...v, values: list, default: start }, false);
  };
  const valuesShown = valuesError ?? errors['values'];
  const startError = errors['default'];
  return (
    <>
      <At path={`${path}.type`}>
        <div className="field">
          <span className="flows-group-label" aria-hidden="true">{m.type}</span>
          <Segmented label={m.type} value={v.type} options={TYPES.map((t) => ({ value: t, label: m.types[t], ...(disabled ? { disabled } : {}) }))} onChange={(t) => { if (t !== v.type) onVar(retype(v, t), true); }} />
          {errors['type'] !== undefined && <span className="err">{errors['type']}</span>}
        </div>
      </At>
      {v.type === 'enum' && (
        <At path={`${path}.values`}>
          <div className="field" role="group" aria-labelledby={ids.values}>
            <span id={ids.values} className="flows-group-label">{m.values}</span>
            <ChipsField label={m.addValue} value={v.values ?? []} disabled={disabled} describedBy={valuesShown !== undefined ? ids.valuesErr : undefined} invalid={valuesShown !== undefined} onChange={setValues} />
            {valuesShown !== undefined ? <span className="err" id={ids.valuesErr}>{valuesShown}</span> : <span className="hint">{m.valuesHint}</span>}
          </div>
        </At>
      )}
      <At path={`${path}.default`}>
        <div className="field">
          <span className="flows-group-label" aria-hidden="true">{m.startsAs}</span>
          <StateValue key={v.type} v={v} value={v.default} label={m.startsAs} disabled={disabled} invalid={startError !== undefined} onChange={(value) => { onVar({ ...v, default: value }, false); }} />
          {startError !== undefined ? <span className="err">{startError}</span> : v.type === 'str' && <span className="hint">{m.idHint}</span>}
        </div>
      </At>
      <At path={`${path}.reducer`}>
        <div className="field">
          <span className="flows-group-label" aria-hidden="true">{m.reducer}</span>
          <Segmented
            label={m.reducer}
            value={v.reducer}
            options={REDUCERS.map((r) => {
              const fitsType = reducerFits(v.type, r);
              const why = r === 'add' ? ids.add : ids.latch;
              return { value: r, label: m.reducers[r], ...(!fitsType || disabled ? { disabled: true } : {}), ...(!fitsType ? { describedBy: why } : {}) };
            })}
            onChange={(r) => { onVar({ ...v, reducer: r }, false); }}
          />
          {!reducerFits(v.type, 'add') && <span className="hint" id={ids.add}>{m.reducerWhy.add}</span>}
          {!reducerFits(v.type, 'latch') && <span className="hint" id={ids.latch}>{m.reducerWhy.latch}</span>}
          {errors['reducer'] !== undefined && <span className="err">{errors['reducer']}</span>}
        </div>
      </At>
    </>
  );
}

interface EditorProps {
  readonly id: string;
  readonly graph: FlowGraph;
  readonly name: string;
  readonly v: StateVar;
  readonly taken: ReadonlySet<string>;
  readonly edit: Edit | undefined;
  readonly issues: readonly PathIssue[];
  readonly onRenamed: (name: string) => void;
  readonly onClose: () => void;
  readonly onDelete: () => void;
}

/** An open key: every change applies at once (undo takes it back). A rename carries the key's uses along. */
function KeyEditor({ id, graph, name, v, taken, edit, issues, onRenamed, onClose, onDelete }: EditorProps) {
  const nameId = useId();
  const nameErrId = useId();
  const deleteId = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const [nameError, setNameError] = useState<string>();
  const disabled = edit === undefined;
  const uses = keyUses(graph, name);
  const mine = issues.filter((i) => i.path === `state.${name}` || i.path?.startsWith(`state.${name}.`));
  const errors: Record<string, string> = {};
  for (const i of mine) errors[i.path?.split('.')[2] ?? 'name'] = issueSentence(i, graph);
  const shownNameError = nameError ?? errors['name'];
  const rename = () => {
    if (draft === null || draft === name) { setDraft(null); return; }
    const problem = nameProblem(draft, taken);
    setNameError(problem ?? undefined);
    if (problem !== null) return;
    edit?.(putKey(graph, name, draft, v), m.changed(draft));
    setDraft(null);
    onRenamed(draft);
  };
  const onKey = (event: KeyboardEvent) => {
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    // An open select popup takes Escape first.
    if (document.querySelector('[role="listbox"]') !== null) return;
    event.preventDefault();
    event.stopPropagation();
    onClose();
  };
  return (
    <div className="st-edit" id={id} role="group" aria-label={m.edit(name)} onKeyDown={onKey}>
      <At path={`state.${name}`}>
        <div className="field">
          <label htmlFor={nameId}>{m.name}</label>
          <input
            id={nameId}
            className="in mono"
            value={draft ?? name}
            readOnly={disabled}
            {...(disabled ? { 'aria-disabled': true as const } : {})}
            aria-invalid={shownNameError !== undefined ? true : undefined}
            aria-describedby={shownNameError !== undefined ? nameErrId : `${nameErrId}-hint`}
            onChange={(event) => { setDraft(event.target.value); setNameError(undefined); }}
            onBlur={rename}
            onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); rename(); } }}
          />
          {shownNameError !== undefined ? <span className="err" id={nameErrId}>{shownNameError}</span> : <span className="hint" id={`${nameErrId}-hint`}>{m.nameHint}</span>}
        </div>
      </At>
      <KeyFields v={v} path={`state.${name}`} disabled={disabled} errors={errors} onVar={(next, retyped) => { edit?.(putKey(graph, name, name, next), retyped ? m.retyped(name) : m.changed(name)); }} />
      <div className="field">
        <span className="flows-group-label">{m.usedBy}</span>
        {uses.length === 0 ? <span className="hint">{m.unused}</span> : <ul className="st-uses">{uses.map((u) => <li key={u.path}>{placeOf(u)}</li>)}</ul>}
      </div>
      {!disabled && (
        <div className="st-actions">
          <Button size="sm" variant="danger" aria-describedby={uses.length > 0 ? deleteId : undefined} onClick={onDelete}>{m.deleteKey}</Button>
          {uses.length > 0 && <span className="hint" id={deleteId}>{m.deleteUsed(uses.length)}</span>}
        </div>
      )}
    </div>
  );
}

interface NewKeyProps {
  readonly taken: ReadonlySet<string>;
  readonly full: boolean;
  readonly onAdd: (name: string, v: StateVar) => void;
  readonly onCancel: () => void;
  readonly submitLabel?: string;
  readonly cancelLabel?: string;
}

/** The New key form: name, type, values, starts as and reducer. A key picker shows it too. */
export function NewKey({ taken, full, onAdd, onCancel, submitLabel = m.addKey, cancelLabel = m.cancel }: NewKeyProps) {
  const titleId = useId();
  const nameId = useId();
  const errId = useId();
  const [name, setName] = useState('');
  const [v, setV] = useState<StateVar>({ type: 'bool', default: false, reducer: 'last' });
  const [error, setError] = useState<string>();
  const first = useRef<HTMLInputElement>(null);
  useEffect(() => { first.current?.focus(); }, []);
  const problem = () => nameProblem(name, taken) ?? (full ? m.full(MAX_STATE_KEYS) : v.type === 'enum' && (v.values ?? []).length < 2 ? messages.editor.issueText.valuesFew : v.type === 'str' && typeof v.default === 'string' && !/^[a-z][a-z0-9_]{0,47}$/.test(v.default) ? m.value.str : null);
  const submit = () => {
    const found = problem();
    setError(found ?? undefined);
    if (found !== null) { first.current?.focus(); return; }
    onAdd(name, v);
  };
  return (
    <form
      className="st-new"
      aria-labelledby={titleId}
      onSubmit={(event) => { event.preventDefault(); submit(); }}
      onKeyDown={(event) => { if (event.key === 'Escape' && document.querySelector('[role="listbox"]') === null) { event.preventDefault(); event.stopPropagation(); onCancel(); } }}
    >
      <h4 id={titleId}>{m.newKey}</h4>
      <div className="field">
        <label htmlFor={nameId}>{m.name}</label>
        <input
          ref={first}
          id={nameId}
          className="in mono"
          value={name}
          aria-invalid={error !== undefined ? true : undefined}
          aria-describedby={error !== undefined ? errId : `${errId}-hint`}
          onChange={(event) => { setName(event.target.value); setError(undefined); }}
          onBlur={() => { if (name !== '') setError(nameProblem(name, taken) ?? undefined); }}
        />
        {error !== undefined ? <span className="err" id={errId}>{error}</span> : <span className="hint" id={`${errId}-hint`}>{m.nameHint}</span>}
      </div>
      <details className="st-reserved"><summary>{m.reserved(SYSTEM_KEYS.length)}</summary>{SYSTEM_KEYS.map((k) => <code key={k}>{k}</code>)}</details>
      <KeyFields v={v} path="state.new" disabled={false} onVar={(next) => { setV(next); setError(undefined); }} />
      <div className="st-actions">
        <Button type="submit" size="sm" variant="primary">{submitLabel}</Button>
        <Button size="sm" variant="quiet" onClick={onCancel}>{cancelLabel}</Button>
      </div>
    </form>
  );
}
