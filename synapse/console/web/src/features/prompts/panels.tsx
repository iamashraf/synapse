import { useId, useState, type ReactNode } from 'react';
import { useMutation } from '@tanstack/react-query';
import { request } from '@/api';
import { useCan } from '@/auth';
import { Banner, Button, EmptyState, ErrorState, Field, Input, Link, Panel, Pill, Select, SkeletonRows, Table, Tooltip, UntrustedText, formatDateTime, formatVersion, href, type Column, type Tone } from '@/ui';
import { messages } from './messages';
import { CODES, NOTE_MAX, promptsEndpoints, useDiff, useRefresh, type Code, type Detail, type Evidence, type Gate, type Release, type Version } from './queries';

export const shortSha = (sha: string) => sha.slice(0, 8);
export const shortId = (id: string) => id.slice(0, 8);
/** A version time as sent (ISO text) or as epoch seconds, in the viewer's zone. */
export const when = (at: string | number) => {
  const ms = typeof at === 'number' ? at * 1000 : Date.parse(at);
  return Number.isNaN(ms) ? String(at) : formatDateTime(new Date(ms).toISOString());
};

/** A check from the gate report: true or "pass" passed, false or "fail" failed, anything else did not run. Never shown as a pass unless it is one. */
function Check({ what, value }: { readonly what: string; readonly value: string | boolean | null }) {
  const g = messages.gate;
  const ok = value === true || value === 'pass';
  const bad = value === false || value === 'fail';
  const tone: Tone = ok ? 'verified' : bad ? 'danger' : 'unverified';
  return <Pill tone={tone} icon={ok ? 'check' : bad ? 'x' : 'minus'}>{ok ? g.passed(what) : bad ? g.failed(what) : g.notRun(what)}</Pill>;
}

export function GateChips({ gate }: { readonly gate: Gate | null }) {
  const g = messages.gate;
  if (gate === null) return <span className="muted">{g.none}</span>;
  return (
    <span className="prompts-chips">
      <Check what={g.checks} value={gate.checks} />
      <Check what={g.heldOut} value={gate.heldOut} />
      <Check what={g.redTeam} value={gate.redTeam} />
      <Check what={g.tokens} value={gate.tokensOk} />
    </span>
  );
}

const outcomeTone = (o: string | undefined): Tone => (o === 'pass' ? 'verified' : o === undefined || o === 'ungraded' ? 'unverified' : 'danger');

function OutcomePill({ outcome }: { readonly outcome: string | undefined }) {
  const b = messages.beforeAfter;
  return <Pill tone={outcomeTone(outcome)}>{outcome === undefined ? b.missing : (b.outcome[outcome] ?? outcome)}</Pill>;
}

type GateCase = NonNullable<Gate['cases']>[number];
interface GateRow { readonly id: string; readonly before: GateCase | undefined; readonly after: GateCase }

/** The recorded gate ran the parent on the same checks as the candidate: show both outcomes and tokens per check. A gate recorded before that existed says so. */
export function BeforeAfterPanel({ version: v }: { readonly version: Version }) {
  const b = messages.beforeAfter;
  const gate = v.gate;
  if (gate === null || v.parent === null) return null;
  const parentCases = gate.parentCases ?? [];
  const cases = gate.cases ?? [];
  if (cases.length === 0) return null;
  const rows: readonly GateRow[] = cases.map((c) => ({ id: c.id, before: parentCases.find((p) => p.id === c.id), after: c }));
  const passed = (list: readonly { readonly outcome: string }[]) => list.filter((c) => c.outcome === 'pass').length;
  const tokens = (c: GateCase | undefined) => (c === undefined || c.tokens === null ? messages.none : c.tokens.toLocaleString());
  const columns: readonly Column<GateRow>[] = [
    { id: 'check', header: b.columns.check, cell: (r) => <span className="mono">{r.id}</span> },
    { id: 'before', header: b.columns.before, cell: (r) => <OutcomePill outcome={r.before?.outcome} /> },
    { id: 'after', header: b.columns.after, cell: (r) => <OutcomePill outcome={r.after.outcome} /> },
    { id: 'tokens', header: b.columns.tokens, align: 'end', cell: (r) => <span className="num">{tokens(r.before)} / {tokens(r.after)}</span> },
  ];
  return (
    <Panel title={b.title(formatVersion(v.parent), formatVersion(v.version))} body="flat">
      <p className="sm muted prompts-ba-note" data-testid="prompts-before-after">
        {parentCases.length === 0 ? b.notRun : b.summary(passed(parentCases), passed(cases), cases.length)}
      </p>
      <Table label={b.tableLabel} columns={columns} rows={rows} getRowId={(r) => r.id} empty={<EmptyState title={messages.none} />} />
    </Panel>
  );
}

export function ModelChips({ models }: { readonly models: readonly string[] }) {
  const a = messages.about;
  return (
    <span className="prompts-chips">
      {models.length === 0 ? <span className="muted sm">{a.noModels}</span> : models.map((x) => <Pill key={x} tone="verified" icon="check">{x}</Pill>)}
    </span>
  );
}

function Row({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return <><dt>{label}</dt><dd>{children}</dd></>;
}

/** Lineage, tokens, scores, the gate and the models it passed on, for one version. `actions` holds the release buttons. */
export function AboutPanel({ version: v, actions }: { readonly version: Version; readonly actions: ReactNode }) {
  const a = messages.about;
  const none = <span className="muted">{messages.none}</span>;
  const scores = Object.entries(v.scores);
  return (
    <Panel title={a.title(formatVersion(v.version))} actions={actions}>
      <dl className="prompts-kv">
        <Row label={a.lineage}>{v.optimizer === null ? none : <span className="mono">{v.optimizer}{v.optimizerVersion === null ? '' : ` ${v.optimizerVersion}`}</span>}</Row>
        <Row label={a.run}>{v.run === undefined ? none : <span className="mono">{v.run}</span>}</Row>
        <Row label={a.dataset}>{v.datasetSha256 === null ? none : <Tooltip text={v.datasetSha256}><span className="mono" tabIndex={0}>{shortSha(v.datasetSha256)}</span></Tooltip>}</Row>
        <Row label={a.cost}>{v.costUsd === null ? none : <span className="num">{a.usd(v.costUsd)}</span>}</Row>
        <Row label={a.tokens}>{v.tokenCount === null ? none : <span className="num">{a.tokenCount(v.tokenCount, v.tokenModel)}</span>}</Row>
        <Row label={a.scores}>{scores.length === 0 ? none : <span className="prompts-chips">{scores.map(([k, s]) => <span key={k} className="mono sm">{k} {s.toFixed(2)}</span>)}</span>}</Row>
        <Row label={messages.versions.columns.gate}><GateChips gate={v.gate} /></Row>
        <Row label={a.passesOn}><ModelChips models={v.modelsPassed} /></Row>
        <Row label={a.sha}><Tooltip text={v.sha256}><span className="mono" tabIndex={0}>{shortSha(v.sha256)}</span></Tooltip></Row>
        {v.frozenChange && <Row label={a.frozen}><Pill tone="locked" icon="lock">{messages.safety}</Pill></Row>}
      </dl>
    </Panel>
  );
}

const n = (value: number | undefined) => (value === undefined ? '0' : String(value));

/** What calls did with this version. Honest when there is nothing: the counts come from call-state audit rows only. */
export function EvidencePanel({ version: v, status }: { readonly version: Version; readonly status: Detail['evidence'] }) {
  const e = messages.evidence;
  const can = useCan();
  const title = e.title(formatVersion(v.version));
  let body: ReactNode;
  if (status !== 'ok') body = <p className="muted">{status === 'off' ? e.off : e.unavailable}</p>;
  else if (v.evidence === null) body = <><p>{e.empty}</p><p className="sm muted">{e.gaps}</p></>;
  else body = <EvidenceBody evidence={v.evidence} link={can('calls.watch')} />;
  return <Panel title={title}>{body}</Panel>;
}

function EvidenceBody({ evidence: ev, link }: { readonly evidence: Evidence; readonly link: boolean }) {
  const e = messages.evidence;
  const { scoredCalls, items } = ev.scorecard;
  return (
    <>
      <dl className="prompts-kv">
        <Row label={e.calls}><span className="num">{n(ev.calls)}</span></Row>
        <Row label={e.refused}><span className="num">{n(ev.refused)}</span></Row>
        <Row label={e.handoffs}><span className="num">{n(ev.handoffs)}</span></Row>
        <Row label={e.guardFlags}><span className="num">{n(ev.guardFlags)}</span></Row>
        <Row label={e.toPerson}><span className="num">{n(ev.toPerson)}</span></Row>
        {ev.ended !== undefined && <Row label={e.ended}>{e.endedLine(ev.ended.hangup ?? 0, ev.ended.closed ?? 0, ev.ended.expired ?? 0)}</Row>}
        <Row label={e.scorecard}>{e.scorecardLine(scoredCalls, items.yes, items.partly, items.no)}</Row>
      </dl>
      {ev.examples.length > 0 && (
        <>
          <h4 className="prompts-h">{e.examples}</h4>
          <ul className="prompts-list" aria-label={e.examplesLabel}>
            {ev.examples.map((x) => (
              <li key={x.callId}>
                {/* Admins hold no calls.watch: the call page would refuse them, so they get the id as text. */}
                {link ? <Link to={href('/wall/:cid', { cid: x.callId })} className="mono" aria-label={e.openCall(shortId(x.callId))}>{shortId(x.callId)}</Link>
                  : <span className="mono" title={x.callId}>{shortId(x.callId)}</span>}
                {x.marks.map((mark) => <span key={mark} className="xs muted">{mark.replace('_', ' ')}</span>)}
              </li>
            ))}
          </ul>
        </>
      )}
      <p className="sm muted">{e.gaps}</p>
    </>
  );
}

const CALL_ID = /^[0-9a-f]{32}$/;

/** Staff feedback on one version, and the form for holders of prompts.feedback. Notes are staff text: UntrustedText. */
export function FeedbackPanel({ agent, version: v }: { readonly agent: string; readonly version: Version }) {
  const f = messages.feedback;
  const can = useCan();
  return (
    <Panel title={f.title(formatVersion(v.version))}>
      {v.feedback.length === 0 ? <p className="muted">{f.none}</p> : (
        <ul className="prompts-list prompts-feedback" aria-label={f.listLabel}>
          {v.feedback.map((x) => (
            <li key={x.id}>
              <span className="prompts-chips">
                <Pill tone={x.code === 'good_example' ? 'verified' : 'unverified'}>{messages.codes[x.code] ?? x.code}</Pill>
                {x.improve && <Pill tone="warning" icon="flag">{f.improve}</Pill>}
              </span>
              {x.note !== '' && <UntrustedText text={x.note} />}
              <span className="xs muted">
                <UntrustedText text={f.byLine(x.author, x.authorRole, when(x.at))} srLabel="" />
                {x.callId !== null && <> · <span className="mono">{f.call(shortId(x.callId))}</span></>}
              </span>
            </li>
          ))}
        </ul>
      )}
      {can('prompts.feedback') && <FeedbackForm key={v.version} agent={agent} version={v.version} />}
    </Panel>
  );
}

function FeedbackForm({ agent, version }: { readonly agent: string; readonly version: string }) {
  const f = messages.feedback;
  const refresh = useRefresh();
  const countId = useId();
  const [code, setCode] = useState<Code>('wrong_answer');
  const [note, setNote] = useState('');
  const [improve, setImprove] = useState(false);
  const [callId, setCallId] = useState('');
  const [touched, setTouched] = useState(false);
  const id = callId.trim().toLowerCase();
  const badId = id !== '' && !CALL_ID.test(id);
  const add = useMutation({
    // The server is strict: an empty call id is left out, not sent as "".
    mutationFn: () => request(promptsEndpoints.feedback, { params: { agent, v: version }, body: { code, note: note.trim(), improve, ...(id === '' ? {} : { call_id: id }) } }),
    onSuccess: async () => {
      setNote(''); setImprove(false); setCallId(''); setTouched(false);
      await refresh();
    },
  });
  return (
    <form className="prompts-form" aria-label={f.add} onSubmit={(event) => { event.preventDefault(); setTouched(true); if (!badId) add.mutate(); }}>
      <Field label={f.code}>
        {(control) => (
          <Select {...control} value={code} options={CODES.map((c) => ({ value: c, label: messages.codes[c] ?? c }))}
            onValueChange={(value) => { const hit = CODES.find((c) => c === value); if (hit) setCode(hit); }} />
        )}
      </Field>
      <Field label={f.note} hint={f.noteHint}>
        {(control) => (
          <textarea {...control} aria-describedby={`${control['aria-describedby'] ?? ''} ${countId}`.trim()} className="in" rows={3}
            value={note} maxLength={NOTE_MAX} autoComplete="off" onChange={(e) => { setNote(e.target.value); }} />
        )}
      </Field>
      <span id={countId} className="xs muted prompts-count" aria-live="polite">{f.noteCount(note.length)}</span>
      <label className="prompts-check"><input type="checkbox" checked={improve} onChange={(e) => { setImprove(e.target.checked); }} /> {f.improve}</label>
      <Field label={f.callId} hint={f.callIdHint} {...(touched && badId ? { error: f.callIdBad } : {})}>
        {(control) => <Input {...control} value={callId} maxLength={32} autoComplete="off" spellCheck={false} onBlur={() => { setTouched(true); }} onChange={(e) => { setCallId(e.target.value); }} />}
      </Field>
      {add.isError && <Banner tone="danger" title={f.failed} />}
      {add.isSuccess && <p className="sm" role="status">{f.added}</p>}
      <div>
        <Button type="submit" loading={add.isPending}>{add.isPending ? f.busy : f.add}</Button>
      </div>
    </form>
  );
}

/**
 * Two versions as text lines: every line is a React text child, never parsed as HTML or markdown. Starts at the selected
 * version against its parent; mount it with key={selected.version} so a new selection starts over.
 */
export function DiffPanel({ agent, versions, selected }: { readonly agent: string; readonly versions: readonly Version[]; readonly selected: Version }) {
  const d = messages.diff;
  const [pair, setPair] = useState(() => ({ from: selected.parent ?? versions[versions.indexOf(selected) + 1]?.version ?? selected.version, to: selected.version }));
  const diff = useDiff(agent, pair.from, pair.to);
  const options = versions.map((v) => ({ value: v.version, label: formatVersion(v.version) }));
  const label = d.linesLabel(formatVersion(pair.from), formatVersion(pair.to));
  let body: ReactNode;
  if (pair.from === pair.to) body = <p className="muted">{d.same}</p>;
  else if (diff.isError) body = <ErrorState title={d.failed} onRetry={() => { void diff.refetch(); }} />;
  else if (!diff.data) body = <SkeletonRows label={d.loading} />;
  else if (diff.data.lines.every((l) => l.op === 'same')) body = <p className="muted">{d.noChange}</p>;
  else {
    body = (
      <>
        <ol className="prompts-diff mono" aria-label={label} data-testid="prompts-diff">
          {diff.data.lines.map((line, i) => (
            <li key={`${String(i)}-${line.op}`} className={line.op === 'add' ? 'prompts-add' : line.op === 'del' ? 'prompts-del' : undefined}>
              <span aria-hidden="true" className="prompts-mark">{line.op === 'add' ? '+' : line.op === 'del' ? '-' : ' '}</span>
              {line.op !== 'same' && <span className="sr">{line.op === 'add' ? d.added : d.removed}</span>}
              <span>{line.text}</span>
            </li>
          ))}
        </ol>
        {diff.data.truncated && <p className="sm muted">{d.truncated}</p>}
      </>
    );
  }
  return (
    <Panel title={d.title}>
      <div className="prompts-pick">
        <Field label={d.from}>{(control) => <Select {...control} value={pair.from} options={options} onValueChange={(from) => { setPair((p) => ({ ...p, from })); }} />}</Field>
        <Field label={d.to}>{(control) => <Select {...control} value={pair.to} options={options} onValueChange={(to) => { setPair((p) => ({ ...p, to })); }} />}</Field>
      </div>
      {body}
    </Panel>
  );
}

export function ReleasesPanel({ releases }: { readonly releases: readonly Release[] }) {
  const r = messages.releases;
  const columns: readonly Column<Release>[] = [
    { id: 'action', header: r.columns.action, cell: (x) => r.actions[x.action] ?? x.action },
    { id: 'change', header: r.columns.change, cell: (x) => <span className="mono prompts-nowrap">{r.change(x.fromVersion === null ? null : formatVersion(x.fromVersion), formatVersion(x.toVersion))}</span> },
    { id: 'actor', header: r.columns.actor, cell: (x) => <span className="prompts-nowrap"><UntrustedText text={r.actor(x.actor, x.role)} /></span> },
    { id: 'reason', header: r.columns.reason, cell: (x) => <UntrustedText text={x.reason} /> },
    { id: 'at', header: r.columns.at, cell: (x) => <span className="prompts-nowrap">{when(x.at)}</span> },
  ];
  return (
    <Panel title={r.title} body="flat">
      <Table label={r.tableLabel} columns={columns} rows={releases} getRowId={(x) => String(x.id)} empty={<EmptyState title={r.none} />} />
    </Panel>
  );
}
