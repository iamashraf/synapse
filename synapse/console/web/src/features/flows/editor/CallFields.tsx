import { useId } from 'react';
import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, type FlowGraph, type JsonValue } from '@/api';
import { Icon, Select, formatVersion } from '@/ui';
import { messages } from '../messages';
import { useFlows } from '../queries';
import { carryOf, stateOf, type StateVar } from './flowState';
import { issueSentence, type PathIssue } from './issueText';
import { lockProps } from './StepFields';
import './FlowState.css';

const c = messages.editor.call;
type Node = FlowGraph['nodes'][number];

interface Props {
  readonly node: Node;
  readonly graph: FlowGraph;
  readonly disabled: boolean;
  readonly reasonId: string | undefined;
  /** This step's current issues: the flow and carry errors show at their field. */
  readonly issues: readonly PathIssue[];
  readonly onPatch: (patch: Readonly<Record<string, JsonValue>>) => void;
}

const kind = (v: StateVar) => c.kind(v.type, v.values ?? []);
const typeWord = (v: StateVar) => messages.editor.flowState.types[v.type];
// The server compares (type, values) as an ordered pair (synapse/flow/validate.py validate_calls), so the order counts.
const sameType = (a: StateVar, b: StateVar) => a.type === b.type && (a.values ?? []).join(',') === (b.values ?? []).join(',');

/** The call step's own fields: the flow to hand the call to, picked from published flows, and the keys it carries, checked against that flow. */
export function CallFields({ node, graph, disabled, reasonId, issues, onPatch }: Props) {
  const flowId = useId();
  const flowErr = useId();
  const carryLabel = useId();
  const flows = useFlows();
  const target = typeof node['flow'] === 'string' ? node['flow'] : '';
  const summary = flows.data?.items.find((f) => f.name === target);
  const active = summary?.active ?? null;
  const theirs = useQuery({ ...apiQuery(endpoints.flowVersion, { params: { name: target, version: active ?? '' } }), enabled: active !== null && target !== graph.flow, staleTime: Infinity });
  const theirState = target === graph.flow ? stateOf(graph) : theirs.data ? stateOf(theirs.data.graph) : undefined;
  const mine = stateOf(graph);
  const carry = carryOf(node);
  const base = `steps.${node.id}`;
  const at = (path: string) => issues.filter((i) => i.path === path).map((i) => issueSentence(i, graph));
  const flowErrors = at(`${base}.flow`);
  const options = (flows.data?.items ?? []).map((f) => (f.name === graph.flow
    ? { value: f.name, label: c.self(f.name), disabled: true }
    : f.active === null ? { value: f.name, label: c.noActive(f.name), disabled: true } : { value: f.name, label: c.active(f.name, formatVersion(f.active)) }));
  const listed = options.some((o) => o.value === target);
  const toggle = (key: string, on: boolean) => { if (!disabled) onPatch({ carry: on ? [...carry, key] : carry.filter((k) => k !== key) }); };
  const rows = [...Object.keys(mine), ...carry.filter((k) => !(k in mine))];

  return (
    <>
      <div className="cl-terminal"><Icon name="info" size="sm" /><span>{c.intro(graph.flow)}</span></div>
      <div className="field" data-path={`${base}.flow`}>
        <label htmlFor={flowId}>{c.flow}<span className="flows-key mono" aria-hidden="true">flow</span></label>
        <Select
          id={flowId}
          {...lockProps({ 'aria-describedby': flowErrors.length > 0 ? flowErr : `${flowErr}-hint` }, disabled, reasonId)}
          {...(flowErrors.length > 0 ? { 'aria-invalid': true as const } : {})}
          value={target}
          options={[...(target === '' ? [{ value: '', label: c.choose }] : []), ...(listed || target === '' ? [] : [{ value: target, label: target }]), ...options]}
          onValueChange={(next) => { if (!disabled && next !== '') onPatch({ flow: next }); }}
        />
        {flowErrors.length > 0 ? <span className="err" id={flowErr}>{flowErrors.join(' ')}</span> : <span className="hint" id={`${flowErr}-hint`}>{flows.isError ? c.flowsFailed : c.flowHint}</span>}
      </div>
      <div className="field" role="group" aria-labelledby={carryLabel}>
        <span id={carryLabel} className="flows-group-label">{c.carry}<span className="flows-key mono" aria-hidden="true">carry</span></span>
        {rows.length === 0 ? <span className="hint">{c.noKeys}</span> : (
          <ul className="cl-carry">
            {rows.map((key) => {
              const v = mine[key];
              const there = theirState?.[key];
              const index = carry.indexOf(key);
              const on = index >= 0;
              const errors = on ? at(`${base}.carry.${String(index)}`) : [];
              const why = theirState === undefined || target === ''
                ? { cls: 'faint', icon: 'minus' as const, text: target === '' ? c.choose : flows.isError || theirs.isError ? c.checkFailed : c.checking }
                : !v ? { cls: 't-bad', icon: 'x' as const, text: errors[0] ?? c.missing(graph.flow) }
                  : !there ? { cls: 'faint', icon: 'minus' as const, text: c.missing(target) }
                    : sameType(v, there) ? { cls: 't-ok', icon: 'check' as const, text: c.same(target, kind(there)) }
                      : { cls: 't-bad', icon: 'x' as const, text: c.differs(typeWord(v), typeWord(there), target) };
              const blocked = !on && (theirState === undefined || !there);
              const id = `${flowId}-carry-${key}`;
              const bad = on && (why.cls === 't-bad' || errors.length > 0);
              return (
                <li key={key} data-path={on ? `${base}.carry.${String(index)}` : undefined}>
                  <input
                    type="checkbox"
                    id={id}
                    checked={on}
                    {...(disabled || blocked ? { 'aria-disabled': true as const } : {})}
                    {...(bad ? { 'aria-invalid': true as const } : {})}
                    aria-describedby={`${id}-why`}
                    onChange={(event) => { if (!blocked) toggle(key, event.target.checked); }}
                  />
                  <label htmlFor={id} className="mono">{key}</label>
                  <span className={`why ${why.cls}`} id={`${id}-why`}><Icon name={why.icon} size="sm" />{errors.length > 0 && why.cls !== 't-bad' ? errors.join(' ') : why.text}</span>
                </li>
              );
            })}
          </ul>
        )}
        {target !== '' && rows.length > 0 && <span className="hint">{c.carryHint(target)}</span>}
      </div>
    </>
  );
}
