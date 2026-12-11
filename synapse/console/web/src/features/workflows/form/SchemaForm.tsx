import { useId, useState } from 'react';
import { Button, Field, Input, Pill, Select, isVerifiedTier, tierLabel } from '@/ui';
import { formMessages as m } from './messages';
import { freshId, severitiesFor, templateTest, withFloors } from './redTeam';
import { useRedTemplates } from '../queries';
import { blank, normalise, resolve, type Choice, type FieldIssue, type FormSpec, type Schema } from './schema';
import './form.css';

interface Ctx {
  readonly spec: FormSpec;
  readonly issues: readonly FieldIssue[];
  readonly root: Readonly<Record<string, unknown>>;
}
interface NodeProps {
  readonly ctx: Ctx;
  readonly node: Schema;
  /** The place in the body, `a.0.b`: server problems point here. */
  readonly path: string;
  readonly value: unknown;
  readonly required: boolean;
  readonly onChange: (value: unknown) => void;
}
type Obj = Readonly<Record<string, unknown>>;

const keyOf = (path: string) => path.split('.').filter((p) => !/^\d+$/.test(p)).join('.');
const humanise = (key: string) => {
  const words = (key.split('.').pop() ?? key).replace(/_/g, ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
};
const CONNECTIONS = new Set(['http', 'sql', 'system', 'mcp']);
/** `http.params.name` is also looked up as `params.name`: the four connection kinds share their field words. */
const inConnection = (key: string) => (CONNECTIONS.has(key.split('.')[0] ?? '') ? key.split('.').slice(1).join('.') : undefined);
const labelOf = (path: string) => {
  const key = keyOf(path);
  const inner = inConnection(key);
  return m.fields[key] ?? (inner === undefined ? undefined : m.connection[inner]) ?? humanise(key);
};
/** A fixed value in words: `state_changing` reads "Actions that change data"; codes like GET stay as they are. */
const valueLabel = (key: string, value: string) => {
  const words = m.values[key] ?? m.values[inConnection(key) ?? ''] ?? m.values[key.split('.').pop() ?? ''];
  return words?.[value] ?? (/^[a-z][a-z0-9_]*$/.test(value) ? humanise(value) : value);
};
const hintOf = (key: string): string | undefined => {
  const inner = inConnection(key);
  return m.hints[key] ?? (inner === undefined ? undefined : m.connectionHints[inner]);
};
/** The server's problems for one field; a list also takes the problems of its entries. */
const serverProblem = (ctx: Ctx, path: string, deep = false) => {
  const hit = ctx.issues.filter((i) => {
    // a grant problem names the tool, not a field
    const at = i.code?.startsWith('grant_') === true ? 'grants' : normalise(i.path ?? '');
    return at === path || (deep && at.startsWith(`${path}.`));
  });
  return hit.length === 0 ? undefined : [...new Set(hit.map((i) => i.message ?? i.code ?? ''))].join('; ');
};

function check(schema: Schema, value: unknown, required: boolean): string | undefined {
  if (value === undefined || value === null || value === '') return required && schema.type !== 'boolean' && (schema.type !== 'string' || schema.pattern !== undefined || schema.maxLength !== undefined) ? m.required : undefined;
  if (typeof value === 'string') {
    if (schema.maxLength !== undefined && value.length > schema.maxLength) return m.tooLong(schema.maxLength);
    if (schema.pattern !== undefined && !new RegExp(schema.pattern).test(value)) return m.pattern;
  }
  if (typeof value === 'number' && ((schema.minimum !== undefined && value < schema.minimum) || (schema.maximum !== undefined && value > schema.maximum))) {
    return m.range(schema.minimum, schema.maximum);
  }
  return undefined;
}

export function SchemaForm({ spec, value, issues, onChange }: {
  readonly spec: FormSpec; readonly value: Obj; readonly issues: readonly FieldIssue[]; readonly onChange: (value: Record<string, unknown>) => void;
}) {
  // a tool's `backend` names the one section its body may hold
  const sections = spec.schema.properties ?? {};
  const kinds = sections['backend']?.enum ?? [];
  const kind = typeof value['backend'] === 'string' ? value['backend'] : 'builtin';
  const name = typeof value['name'] === 'string' ? value['name'] : '';
  const shown = { ...spec.schema, properties: Object.fromEntries(Object.entries(sections).filter(([k]) => !kinds.includes(k) || k === kind || value[k] != null)) };
  // the studio offers "this tool" first when its template has a backend; its label and presence follow the kind here
  const impls = (spec.choices['impl'] ?? []).filter((c) => spec.template['backend'] === undefined || c.value !== spec.template['name']);
  const choices = kinds.length === 0 ? spec.choices : { ...spec.choices, impl: kind === 'builtin' ? impls : [{ value: name, label: m.thisTool(kind) }] };
  const change = (next: Record<string, unknown>) => {
    if (kinds.length === 0 || next['backend'] === value['backend']) { onChange(next); return; }
    const to = typeof next['backend'] === 'string' ? next['backend'] : 'builtin';
    // shortcut: what was typed in the old kind's section is dropped, keep it aside if people switch back and forth
    const body = Object.fromEntries(Object.entries(next).filter(([k]) => !kinds.includes(k) && !(k === 'impl' && next['impl'] === name)));
    const section = sections[to];
    const fresh = section === undefined ? undefined : blank(resolve(section, spec.schema).schema, spec.schema) as Record<string, unknown>;
    // a new MCP tool has nothing chosen: its write flag is left out, so it is not mistaken for an older tool's assumed one
    if (to === 'mcp' && fresh !== undefined) delete fresh['write'];
    onChange({ ...body, ...(fresh === undefined ? {} : { [to]: fresh, impl: name }) });
  };
  const granted = Array.isArray(value['grants']) ? value['grants'] : [];
  const withRed = { ...choices, 'red_team.must_not_call': (choices['grants'] ?? []).filter((c) => granted.includes(c.value)) };
  const ctx = { spec: { ...spec, choices: withRed }, issues, root: value };
  const formId = useId();
  const sectionId = (title: string) => `${formId}-${title.toLowerCase().replace(/\W+/g, '-')}`;
  const keys = Object.keys(shown.properties);
  const placed = new Set(m.sections.flatMap(([, ks]) => ks));
  const groups = [...m.sections, [m.more, keys.filter((k) => !placed.has(k))] as const]
    .map(([title, ks]) => [title, keys.filter((k) => ks.includes(k))] as const)
    .filter(([, ks]) => ks.length > 0);
  return (
    <div className="wf-form">
      {groups.length > 2 && (
        <nav className="wf-index" aria-label={m.jumpTo}>
          {groups.map(([title]) => (
            <Button key={title} variant="quiet" size="sm" onClick={() => { document.getElementById(sectionId(title))?.scrollIntoView({ block: 'start' }); }}>{title}</Button>
          ))}
        </nav>
      )}
      {groups.map(([title, ks]) => (
        <section key={title} className="wf-section" id={sectionId(title)}>
          <h4>{title}</h4>
          <Properties ctx={ctx} node={{ ...shown, properties: Object.fromEntries(ks.map((k) => [k, shown.properties[k] ?? {}])) }} path="" value={value} onChange={change} />
        </section>
      ))}
    </div>
  );
}


function Properties({ ctx, node, path, value, onChange }: {
  readonly ctx: Ctx; readonly node: Schema; readonly path: string; readonly value: Obj; readonly onChange: (value: Record<string, unknown>) => void;
}) {
  return Object.entries(node.properties ?? {}).map(([key, child]) => (
    <Node key={key} ctx={ctx} node={child} path={path === '' ? key : `${path}.${key}`} value={value[key]}
      required={node.required?.includes(key) === true}
      onChange={(v) => {
        onChange(v === undefined ? Object.fromEntries(Object.entries(value).filter(([k]) => k !== key)) : { ...value, [key]: v });
      }} />
  ));
}

function Group({ legend, hint, problem, children }: { readonly legend: string; readonly hint?: string | undefined; readonly problem?: string | undefined; readonly children: React.ReactNode }) {
  const id = useId();
  return (
    <fieldset className="wf-group" aria-describedby={[hint && `${id}-h`, problem && `${id}-e`].filter(Boolean).join(' ') || undefined}>
      <legend>{legend}</legend>
      {hint !== undefined && hint !== '' && <p className="hint" id={`${id}-h`}>{hint}</p>}
      {problem !== undefined && <p className="err" id={`${id}-e`}>{problem}</p>}
      {children}
    </fieldset>
  );
}

function Node(props: NodeProps) {
  const { ctx, path, value, onChange } = props;
  const { schema, optional } = resolve(props.node, ctx.spec.schema);
  const required = props.required && !optional;
  const key = keyOf(path);
  const label = labelOf(path);
  // an MCP tool's names depend on the server picked above it: the spec lists them as `mcp.tool@<server>`
  const mcp = ctx.root['mcp'];
  const server = typeof mcp === 'object' && mcp !== null && 'server' in mcp && typeof mcp.server === 'string' ? mcp.server : '';
  let choices = ctx.spec.choices[key === 'mcp.tool' ? `mcp.tool@${server}` : key];
  // a name saved earlier that is no longer listed stays visible, so it can be kept or replaced
  if (choices !== undefined && (key === 'mcp.server' || key === 'mcp.tool') && typeof value === 'string' && value !== '' && !choices.some((c) => c.value === value)) {
    choices = [...choices, { value }];
  }

  if (key === 'mcp.write') return null; // derived from the capabilities
  if (key === 'red_team') return <RedTeamNode {...props} />;
  if (key === 'red_team.severity') {
    // the floor of the category: a test cannot be saved below it
    const entry = (Array.isArray(ctx.root['red_team']) ? ctx.root['red_team'] : [])[Number(path.split('.')[1])] as Obj | undefined;
    choices = severitiesFor(entry?.['category']).map((v): Choice => ({ value: v, label: valueLabel(key, v) }));
  }
  if (key === 'mcp.capabilities') return <CapabilitiesNode {...props} />;
  if (schema.properties !== undefined) {
    const on = typeof value === 'object' && value !== null;
    return (
      <Group legend={label} hint={hintOf(key)} problem={serverProblem(ctx, path)}>
        {optional && (
          <label className="wf-tick">
            <input type="checkbox" checked={on} onChange={(e) => { onChange(e.target.checked ? blank(schema, ctx.spec.schema) : null); }} />
            <span>{m.include(label)}</span>
          </label>
        )}
        {(!optional || on) && <Properties ctx={ctx} node={schema} path={path} value={on ? value as Obj : {}} onChange={onChange} />}
      </Group>
    );
  }
  if (schema.type === 'array') return <ListNode {...props} node={schema} />;
  if (schema.type === 'object') {
    const from = m.keysFrom[key];
    if (from === undefined) return <JsonNode {...props} />;
    const keys = (ctx.root[from] ?? []) as readonly string[];
    const map = (value ?? {}) as Obj;
    const item = typeof schema.additionalProperties === 'object' ? schema.additionalProperties : {};
    return (
      <Group legend={label} hint={hintOf(key)} problem={serverProblem(ctx, path)}>
                {keys.map((k) => (
          <Field key={k} label={m.noteFor(k)} {...problemProp(serverProblem(ctx, `${path}.${k}`))}>
            {(c) => <Input {...c} value={typeof map[k] === 'string' ? map[k] : ''} maxLength={item.maxLength} onChange={(e) => { onChange({ ...map, [k]: e.target.value }); }} />}
          </Field>
        ))}
      </Group>
    );
  }
  if (/^(http|sql|system|mcp)\.data_class$/.test(key)) return <PublicTick {...props} />;
  if (schema.type === 'boolean') {
    return (
      <label className="wf-tick">
        <input type="checkbox" checked={value === true} onChange={(e) => { onChange(e.target.checked); }} />
        <span>{label}</span>
      </label>
    );
  }
  const fixed = schema.const !== undefined ? [schema.const] : schema.enum;
  const options = choices ?? fixed?.map((v): Choice => ({ value: v, label: v === 'unverified' || isVerifiedTier(v) ? tierLabel(v) : valueLabel(key, v) }));
  if (options !== undefined) {
    const NONE = '';
    // a tool with no backend is built in, so that is what the kind shows
    const unset = key === 'backend' ? 'builtin' : NONE;
    return (
      <Field label={label} {...hintProp(hintOf(key))} {...problemProp(serverProblem(ctx, path))}>
        {(c) => (
          <Select {...c} value={typeof value === 'string' ? value : unset}
            options={[...((required && typeof value === 'string') || unset !== NONE ? [] : [{ value: NONE, label: required ? m.choose : m.none }]), ...options.map((o) => ({ value: o.value, label: o.label ?? o.value }))]}
            onValueChange={(v) => { onChange(v === NONE ? (optional ? null : undefined) : v); }} />
        )}
      </Field>
    );
  }
  // a cleared "or null" field is null again: the studio refuses an empty name
  return <ScalarNode {...props} node={schema} required={required} onChange={(v) => { onChange(optional && v === '' ? null : v); }} />;
}

/** The agent's red team: what the tests cover, a template to start from, then the list of tests. */
function RedTeamNode(props: NodeProps) {
  const { ctx, node, value, onChange } = props;
  const r = m.redTeam;
  const list = Array.isArray(value) ? value as unknown[] : [];
  const item = resolve(resolve(node, ctx.spec.schema).schema.items ?? {}, ctx.spec.schema).schema;
  const categories = resolve(item.properties?.['category'] ?? {}, ctx.spec.schema).schema.enum ?? [];
  const max = resolve(node, ctx.spec.schema).schema.maxItems ?? 10;
  // the studio's own templates; one whose category the form's schema does not list is not offered
  const templates = (useRedTemplates().data?.templates ?? []).filter((t) => categories.includes(String(t['category'])));
  const ids = list.map((t) => (typeof t === 'object' && t !== null ? (t as Obj)['id'] : undefined)).filter((x): x is string => typeof x === 'string');
  return (
    <>
      <div className="wf-redteam">
        <Pill tone="warning">{r.scope}</Pill>
        <p className="hint">{r.scopeNote}</p>
        {list.length < max ? (
          <Field label={r.template}>
            {(c) => (
              <Select {...c} value="" options={[{ value: '', label: r.pick }, ...templates.map((t) => ({ value: String(t['category']), label: String(t['title'] ?? t['category']) }))]}
                onValueChange={(v) => {
                  const t = templates.find((x) => x['category'] === v);
                  if (t !== undefined) { const test = templateTest(t); onChange([...list, { ...test, id: freshId(String(test['id']), ids) }]); }
                }} />
            )}
          </Field>
        ) : <p className="hint">{r.max(max)}</p>}
      </div>
      <ListNode {...props} node={node} onChange={(v) => { onChange(Array.isArray(v) ? withFloors(v) : v); }} />
    </>
  );
}

/** What an MCP tool can do. A body from before this list shows what its write flag implies, as assumed, until a choice is made. */
function CapabilitiesNode({ ctx, path, value, onChange }: NodeProps) {
  const id = useId();
  const c = m.capabilities;
  const mcp = ctx.root['mcp'] as Obj | undefined;
  const old = value === undefined && mcp !== undefined && 'write' in mcp;
  const chosen = Array.isArray(value) ? value as string[] : old ? (mcp['write'] === false ? ['read'] : ['write', 'execute']) : [];
  const problem = serverProblem(ctx, path);
  const note = chosen.length === 0 ? c.none : chosen.every((v) => v === 'read') ? c.readOnly : c.confirm;
  return (
    <fieldset className="wf-group" aria-describedby={`${id}-n`}>
      <legend>{c.legend}</legend>
      {old && <p className="hint">{c.assumed}</p>}
      <div className="wf-picks">
        {c.options.map((o) => (
          <label key={o.value} className="wf-tick">
            <input type="checkbox" checked={chosen.includes(o.value)}
              onChange={(e) => {
                const next = c.options.map((x) => x.value).filter((v) => (v === o.value ? e.target.checked : chosen.includes(v)));
                onChange(next.length === 0 ? null : next);
              }} />
            <span className="wf-pick"><span>{o.label}</span><span className="xs muted">{o.hint}</span></span>
          </label>
        ))}
      </div>
      <p className={chosen.length === 0 || problem !== undefined ? 'err' : 'hint'} id={`${id}-n`}>{problem ?? note}</p>
    </fieldset>
  );
}

/** A studio tool's data class as one box: unticked is customer data, so its results stay hidden. */
function PublicTick({ ctx, path, value, onChange }: NodeProps) {
  const id = useId();
  const problem = serverProblem(ctx, path);
  return (
    <div className="wf-group">
      <label className="wf-tick">
        <input type="checkbox" checked={value === 'public'} aria-describedby={problem === undefined ? `${id}-h` : `${id}-e`}
          onChange={(e) => { onChange(e.target.checked ? 'public' : 'customer_data'); }} />
        <span>{m.publicInfo}</span>
      </label>
      {problem === undefined ? <p className="hint" id={`${id}-h`}>{m.publicInfoHint}</p> : <p className="err" id={`${id}-e`}>{problem}</p>}
    </div>
  );
}

const hintProp = (hint: string | undefined) => (hint === undefined || hint === '' ? {} : { hint });
const problemProp = (error: string | undefined) => (error === undefined ? {} : { error });

function ScalarNode({ ctx, node: schema, path, value, required, onChange }: NodeProps) {
  const [left, setLeft] = useState(false);
  const key = keyOf(path);
  const number = schema.type === 'number' || schema.type === 'integer';
  const shown = typeof value === 'string' || typeof value === 'number' ? String(value) : '';
  const error = serverProblem(ctx, path) ?? (left ? check(schema, value, required) : undefined);
  const hint = hintOf(key) ?? (number ? m.between(schema.minimum, schema.maximum) : schema.maxLength !== undefined && schema.maxLength > 100 ? m.upTo(schema.maxLength) : undefined);
  const set = (text: string) => {
    if (number) onChange(text === '' ? undefined : Number(text));
    // one line: the studio refuses control characters
    else onChange(text.replace(/[\r\n]+/g, ' '));
  };
  const long = !number && (schema.maxLength ?? 0) > 100;
  return (
    <Field label={labelOf(path)} {...hintProp(hint)} {...problemProp(error)}>
      {(c) => long
        ? <textarea {...c} className="in wf-area" rows={3} value={shown} maxLength={schema.maxLength} onBlur={() => { setLeft(true); }} onChange={(e) => { set(e.target.value); }} />
        : <Input {...c} value={shown} readOnly={path === 'name'} required={required && path !== 'name'}
            {...(number ? { type: 'number', min: schema.minimum, max: schema.maximum, step: schema.type === 'integer' ? 1 : 0.05 } : { maxLength: schema.maxLength })}
            onBlur={() => { setLeft(true); }} onChange={(e) => { set(e.target.value); }} />}
    </Field>
  );
}

function ListNode({ ctx, node: schema, path, value, onChange }: NodeProps) {
  const list = Array.isArray(value) ? value as unknown[] : [];
  const key = keyOf(path);
  const label = labelOf(path);
  const item = resolve(schema.items ?? {}, ctx.spec.schema).schema;
  const choices = ctx.spec.choices[key] ?? item.enum?.map((v): Choice => ({ value: v, label: valueLabel(key, v) }));
  const count = m.between(schema.minItems, schema.maxItems);

  if (choices !== undefined) {
    // a value that is no longer offered stays visible, so it can be removed
    const gone = (list as string[]).filter((v) => !choices.some((c) => c.value === v)).map((v): Choice => ({ value: v }));
    return (
      <Group legend={label} hint={hintOf(key) ?? count} problem={serverProblem(ctx, path, true)}>
        {choices.length + gone.length === 0 && <p className="hint">{m.noChoices}</p>}
        <div className="wf-picks">
          {[...choices, ...gone].map((c) => (
            <label key={c.value} className="wf-tick">
              <input type="checkbox" checked={list.includes(c.value)}
                onChange={(e) => { onChange(e.target.checked ? [...list, c.value] : list.filter((v) => v !== c.value)); }} />
              <span className="wf-pick">
                <span>{c.label ?? c.value}</span>
                {c.tier !== undefined && <span className="xs muted">{tierLabel(c.tier)}</span>}
                {c.state_changing === true && <Pill tone="warning">{m.changesData}</Pill>}
              </span>
            </label>
          ))}
        </div>
      </Group>
    );
  }
  if (item.type === 'string') {
    return (
      <Field label={label} hint={`${m.onePerLine} ${count}`.trim()} {...problemProp(serverProblem(ctx, path, true))}>
        {(c) => <textarea {...c} className="in wf-area" rows={Math.max(3, Math.min(list.length + 1, 12))} value={list.join('\n')}
          onChange={(e) => { onChange(e.target.value === '' ? [] : e.target.value.split('\n')); }} />}
      </Field>
    );
  }
  return (
    <Group legend={label} hint={hintOf(key) ?? count} problem={serverProblem(ctx, path)}>
      {list.map((entry, i) => (
        <Group key={i} legend={m.entry(label, i + 1)} problem={serverProblem(ctx, `${path}.${String(i)}`)}>
          <Properties ctx={ctx} node={item} path={`${path}.${String(i)}`} value={entry as Obj}
            onChange={(v) => { onChange(list.map((x, j) => (j === i ? v : x))); }} />
          <div><Button onClick={() => { onChange(list.filter((_, j) => j !== i)); }}>{m.remove(label, i + 1)}</Button></div>
        </Group>
      ))}
      {list.length < (schema.maxItems ?? Infinity) && (
        <div><Button icon="plus" onClick={() => { onChange([...list, blank(item, ctx.spec.schema)]); }}>{m.add(label)}</Button></div>
      )}
    </Group>
  );
}

/** Anything the form has no control for: edited as JSON, so no kind is ever stuck. */
function JsonNode({ ctx, path, value, onChange }: NodeProps) {
  const [text, setText] = useState(() => JSON.stringify(value ?? {}, null, 2));
  const [bad, setBad] = useState(false);
  return (
    <Field label={labelOf(path)} {...problemProp(bad ? m.badJson : serverProblem(ctx, path, true))}>
      {(c) => <textarea {...c} className="in wf-area mono" rows={6} value={text} onChange={(e) => {
        setText(e.target.value);
        try { onChange(JSON.parse(e.target.value) as unknown); setBad(false); } catch { setBad(true); }
      }} />}
    </Field>
  );
}
