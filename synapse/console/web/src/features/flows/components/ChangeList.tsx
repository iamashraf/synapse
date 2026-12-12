import { Fragment, type ReactNode } from 'react';
import type { FlowEdge, FlowNode, FlowVersionInfo } from '@/api';
import { isApiError } from '@/api';
import { ErrorState, Field, Icon, Pill, Select, SkeletonRows, UntrustedText, formatVersion, stepTypeLabel, type IconName } from '@/ui';
import { summaryOf } from '../canvas';
import { diffGraphs, isSame, listChange, type GraphDiff } from '../diff';
import { fieldLabel } from '../editor/labels';
import { messages } from '../messages';
import { newestFirst } from '../format';
import { useCatalogue, useVersionPair } from '../queries';
import './Views.css';

const m = messages.diff;
type Tag = 'added' | 'changed' | 'removed';
const icons: Readonly<Record<Tag, IconName>> = { added: 'plus', changed: 'sliders', removed: 'minus' };

/** The tag says it in words and an icon, so the colour only repeats it. */
const TagMark = ({ tag }: { readonly tag: Tag }) => <span className={`flows-change-tag is-${tag}`}><Icon name={icons[tag]} size="sm" />{m.tag[tag]}</span>;

function Card({ tag, title, onPick, children }: { readonly tag: Tag | null; readonly title: ReactNode; readonly onPick?: () => void; readonly children?: ReactNode }) {
  const body = (
    <>
      <b>{tag && <TagMark tag={tag} />}{tag && ' '}{title}</b>
      {children}
    </>
  );
  return onPick ? <button type="button" className="flows-change" onClick={onPick}>{body}</button> : <div className="flows-change is-plain">{body}</div>;
}

const edgeGroups = (edges: readonly FlowEdge[]) => {
  const groups = new Map<string, { from: string; to: string; events: string[] }>();
  for (const e of edges) {
    const key = `${e.from}>${e.to}`;
    const group = groups.get(key) ?? { from: e.from, to: e.to, events: [] };
    group.events.push(e.event);
    groups.set(key, group);
  }
  return [...groups.values()];
};

function counts(d: GraphDiff): string {
  const c = m.count;
  return [
    d.added.length > 0 && c.added(d.added.length),
    d.changed.length > 0 && c.changed(d.changed.length),
    d.removed.length > 0 && c.removed(d.removed.length),
    d.edgesAdded.length > 0 && c.edgesAdded(d.edgesAdded.length),
    d.edgesRemoved.length > 0 && c.edgesRemoved(d.edgesRemoved.length),
    d.start !== null && c.start,
    d.description && c.description,
    d.state && c.state,
  ].filter((part): part is string => part !== false).join(', ');
}

interface ChangeListProps {
  readonly flow: string;
  readonly from: string;
  readonly to: string;
  readonly versions: readonly FlowVersionInfo[];
  readonly onFrom: (version: string) => void;
  /** A card was clicked: the step it is about. */
  readonly onPick: (stepId: string) => void;
  /** Publish and Reject, at the foot. */
  readonly foot: ReactNode;
}

/** What changed from `from` to `to`, as cards. The dock of the Changes view. */
export function ChangeList({ flow, from, to, versions, onFrom, onPick, foot }: ChangeListProps) {
  const pair = useVersionPair(flow, from, to);
  const catalogue = useCatalogue().data;
  const others = newestFirst(versions).filter((v) => v.version.localeCompare(to, 'en', { numeric: true }) < 0);
  const toolLabel = (name: string) => catalogue?.tools.find((t) => t.name === name)?.label ?? name;
  const stateChanging = (name: string) => catalogue?.tools.find((t) => t.name === name)?.stateChanging ?? false;
  const step = (n: FlowNode, tag: Tag) => (
    <Card key={`${tag}:${n.id}`} tag={tag} title={n.id} onPick={() => { onPick(n.id); }}>
      <span>{summaryOf(n, catalogue) === stepTypeLabel(n.type) ? stepTypeLabel(n.type) : `${stepTypeLabel(n.type)} · ${summaryOf(n, catalogue)}`}</span>
    </Card>
  );
  const edges = (list: readonly FlowEdge[], tag: 'added' | 'removed') => edgeGroups(list).map((g) => (
    <Card key={`${tag}:${g.from}>${g.to}`} tag={tag} title={m.connection(g.from, g.to)} onPick={() => { onPick(g.from); }}>
      <span className="mono">{g.events.join(', ')}</span>
    </Card>
  ));
  const body = () => {
    if (from === '') return <p className="hint">{m.noOlder}</p>;
    if (pair.from.data === undefined || pair.to.data === undefined) {
      const error = pair.from.error ?? pair.to.error;
      if (pair.from.isError || pair.to.isError) {
        return (
          <ErrorState title={m.error.title} onRetry={() => { void pair.from.refetch(); void pair.to.refetch(); }} reference={isApiError(error) ? error.ref : undefined}>
            {m.error.body}
          </ErrorState>
        );
      }
      return <SkeletonRows label={m.loading} />;
    }
    const d = diffGraphs(pair.from.data.graph, pair.to.data.graph);
    if (isSame(d)) return <p>{m.same}</p>;
    return (
      <>
        <span className="hint">{counts(d)}. {m.hint}</span>
        {d.start !== null && <Card tag="changed" title={m.start(d.start.from, d.start.to)} onPick={() => { onPick(d.start?.to ?? ''); }} />}
        {d.description && <Card tag="changed" title={m.descriptionTitle}><span>{m.description}</span></Card>}
        {d.state && <Card tag="changed" title={m.stateTitle}><span>{m.stateChanged}</span></Card>}
        {d.added.map((n) => step(n, 'added'))}
        {d.removed.map((n) => step(n, 'removed'))}
        {d.changed.map((c) => (
          <Card key={`changed:${c.id}`} tag="changed" title={c.id} onPick={() => { onPick(c.id); }}>
            {c.fields.map((f) => {
              const list = listChange(f.from, f.to);
              return (
                <span key={f.name} className="flows-change-field">
                  <span>{fieldLabel(f.name)} <span className="mono hint" aria-hidden="true">{f.name}</span></span>
                  {list ? (
                    <span className="flows-change-chips">
                      {list.kept.map((t) => <Pill key={`k${t}`} tone="unverified" icon="check">{toolLabel(t)}</Pill>)}
                      {list.added.map((t) => (
                        <Fragment key={`a${t}`}>
                          <Pill tone="verified" icon="plus"><span className="sr">{m.tag.added}: </span>{toolLabel(t)}<span className="mono" aria-hidden="true">{t}</span></Pill>
                          {stateChanging(t) && <Pill tone="warning" icon="alert">{m.changesState}</Pill>}
                        </Fragment>
                      ))}
                      {list.removed.map((t) => <Pill key={`r${t}`} tone="danger" icon="minus"><span className="sr">{m.tag.removed}: </span>{toolLabel(t)}<span className="mono" aria-hidden="true">{t}</span></Pill>)}
                    </span>
                  ) : (
                    <span>
                      {m.from} <UntrustedText text={f.from === '' ? m.empty : f.from} />, {m.to} <UntrustedText text={f.to === '' ? m.empty : f.to} />
                    </span>
                  )}
                </span>
              );
            })}
          </Card>
        ))}
        {edges(d.edgesAdded, 'added')}
        {edges(d.edgesRemoved, 'removed')}
      </>
    );
  };
  return (
    <div className="flows-changes">
      <h3>{from === '' ? m.titleOnly(formatVersion(to)) : m.title(formatVersion(from), formatVersion(to))}</h3>
      {others.length > 0 && (
        <Field label={m.compare}>
          {(control) => (
            <Select {...control} value={from} options={others.map((v) => ({ value: v.version, label: formatVersion(v.version) }))} onValueChange={onFrom} />
          )}
        </Field>
      )}
      {body()}
      <div className="flows-changes-foot" role="group" aria-label={m.footLabel}>{foot}</div>
    </div>
  );
}
