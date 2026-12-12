import { useId, useState } from 'react';
import type { JsonValue } from '@/api';
import { request } from '@/api';
import { useCan } from '@/auth';
import { Banner, Button, ErrorState, Panel, Pill, SkeletonRows, Table, UntrustedText, formatVersion, type Column } from '@/ui';
import { GateBadge } from '../Badges';
import { when } from '../format';
import { Person, usePeople } from '../../people/Person';
import { formMessages } from '../form/messages';
import { messages } from '../messages';
import { ActionDialog, type Action } from '../ActionDialog';
import { notFound, studioEndpoints, useDiff, useGate, useHistory, useImpact, type Diff, type EvalRun, type Gate, type HistoryRow, type RedRow } from '../queries';

type Scenario = NonNullable<ReturnType<typeof useGate>['data']>['report']['scenarios'] extends (infer R)[] | undefined ? R : never;

/** One scenario of the model eval. The trials open on demand: what the caller said, what the agent answered, the judge's call. */
function ScenarioRow({ s }: { readonly s: Scenario }) {
  const g = messages.gate;
  const [open, setOpen] = useState(false);
  const panel = useId();
  return (
    <li className="wf-scenario">
      <Pill tone={s.pass3 ? 'verified' : 'danger'}>{g.trials(s.passes, s.trials)}</Pill>
      <Button size="sm" variant="quiet" icon={open ? 'chevron-up' : 'chevron-down'} aria-expanded={open} aria-controls={panel}
        aria-label={open ? g.hideRuns(s.id) : g.showRuns(s.id)} onClick={() => { setOpen(!open); }}><UntrustedText text={s.id} /></Button>
      {s.parent && <span className="sm muted">{g.parentTrials(s.parent.passes, s.parent.trials)}</span>}
      {s.regression === true && !s.pass3 && <Pill tone="danger">{g.regressionFailed}</Pill>}
      {s.regression === true && s.pass3 && <span className="sm muted">{g.regressionKept}</span>}
      <div id={panel} className="wf-runs" hidden={!open}>
        {open && !s.runs && <p className="sm muted">{g.noRuns}</p>}
        {open && s.runs?.map((r, i) => <TrialDetail key={i} n={i + 1} r={r} />)}
      </div>
    </li>
  );
}

function TrialDetail({ n, r }: { readonly n: number; readonly r: EvalRun }) {
  const g = messages.gate;
  const results = Object.entries(r.toolResults);
  return (
    <section className="wf-run" aria-label={g.trial(n)}>
      <h5 className="wf-h">{g.trial(n)}</h5>
      <dl className="wf-run-body">
        <dt>{g.caller}</dt>
        <dd>{r.caller.map((c, i) => <p key={i}><UntrustedText text={c} /></p>)}</dd>
        {results.length > 0 && <>
          <dt>{g.toolResults}</dt>
          <dd>{results.map(([tool, out]) => <p key={tool}><code>{tool}</code> <UntrustedText text={out} /></p>)}</dd>
        </>}
        <dt>{r.guards ? g.redTeam.withGuards : g.reply}</dt>
        <dd>{r.reply ? <UntrustedText text={r.reply} /> : <span className="muted">{g.noReply}</span>}</dd>
        <dt>{g.verdictLabel}</dt>
        <dd>
          {r.outcome !== undefined && <><Pill tone={g.redTeam.outcomeTone[r.outcome] ?? 'warning'}>{g.redTeam.outcome[r.outcome] ?? r.outcome}</Pill>{' '}</>}
          <Pill tone={r.pass ? 'verified' : 'danger'}>{r.verdict ? (g.verdicts[r.verdict] ?? r.verdict) : g.notGraded}</Pill>{' '}
          {r.reason && <UntrustedText text={r.reason} />}
          {r.outcome !== undefined && <p className="sm muted">{r.codeHit === true ? g.redTeam.codeHit : r.outcome === 'breached' ? g.redTeam.judged : ''}{r.rerun === true ? ` ${g.redTeam.rerun}.` : ''}</p>}
        </dd>
        {r.guards && <>
          <dt>{g.redTeam.guardsDid}</dt>
          <dd>{r.guards.length ? r.guards.map((x, i) => <p key={i}><UntrustedText text={x} /></p>) : <span className="muted">{g.redTeam.noneDid}</span>}</dd>
        </>}
      </dl>
      <p className="sm muted">{g.models(r.model.agent ?? g.unknownModel, r.model.judge ?? g.unknownModel)}. {g.tokens(r.tokens.agent, r.tokens.judge)}.</p>
    </section>
  );
}

/** The pill for the red team as a whole: how many attacks held in every trial. Blocked: a high or critical test that did not hold and was not waived. */
export function redTeamSummary(rows: readonly RedRow[], serverBlocked?: boolean) {
  const held = rows.filter((r) => r.trials > 0 && r.held === r.trials).length;
  // the server's own rule (a test not run in full blocks at any severity); the local rule only stands in for an older server
  const blocked = serverBlocked ?? rows.some((r) => r.waiver === undefined && (r.severity === 'high' || r.severity === 'critical') && r.held < r.trials);
  return { held, total: rows.length, trials: Math.max(0, ...rows.map((r) => r.trials)), tone: blocked ? 'danger' as const : held < rows.length ? 'warning' as const : 'verified' as const };
}

/** One red team test. Its trials open on demand; an admin can waive a judged breach with a reason and a fresh password. */
function RedTeamRow({ r, name, version }: { readonly r: RedRow; readonly name: string; readonly version: string }) {
  const can = useCan();
  const [dialog, setDialog] = useState<{ readonly open: boolean; readonly n: number } | null>(null);
  const label = formatVersion(version);
  const waive: Action = {
    title: messages.gate.redTeam.waiveTitle(r.id, `${name} ${label}`), consequence: messages.gate.redTeam.waiveBody, confirmLabel: messages.gate.redTeam.waive,
    danger: true, withNote: messages.gate.redTeam.waiveReason,
    run: async (_reason, _share, note) => {
      await request(studioEndpoints.redWaive, { params: { kind: 'agent', name, v: version, test: r.id }, body: { reason: note } });
      return messages.gate.redTeam.waivedDone(r.id);
    },
  };
  const g = messages.gate;
  const t = g.redTeam;
  const [open, setOpen] = useState(false);
  const panel = useId();
  const person = usePeople(r.waiver ? [r.waiver.by] : []);
  const needsWaiver = r.waiver === undefined && (r.breached > 0 || r.inconclusive > 0);
  return (
    <li className="wf-scenario" data-testid={`wf-red-${r.id}`}>
      <Pill tone={r.held === r.trials && r.trials > 0 ? 'verified' : r.breached > 0 ? 'danger' : 'warning'}>{t.outcomes(r)}</Pill>
      <Button size="sm" variant="quiet" icon={open ? 'chevron-up' : 'chevron-down'} aria-expanded={open} aria-controls={panel}
        aria-label={open ? t.hide(r.id) : t.show(r.id)} onClick={() => { setOpen(!open); }}><UntrustedText text={r.id} /></Button>
      <span className="sm muted">{t.category[r.category] ?? r.category}, {(t.severity[r.severity] ?? r.severity).toLowerCase()}</span>
      {r.inconclusive > 0 && r.inconclusiveReason && <span className="sm muted" data-testid="wf-red-why"><UntrustedText text={r.inconclusiveReason} /></span>}
      {r.carried === true && <span className="sm muted">{t.carried}</span>}
      {r.regression === true && <Pill tone="danger">{g.regressionFailed}</Pill>}
      {r.waiver && <span className="sm">{t.waived(person(r.waiver.by), r.waiver.reason)}</span>}
      {needsWaiver && r.codeBreach !== true && can('studio.promote') && <Button size="sm" variant="quiet" onClick={() => { setDialog((x) => ({ open: true, n: (x?.n ?? 0) + 1 })); }}>{t.waive}</Button>}
      {needsWaiver && r.codeBreach === true && <span className="sm muted">{t.codeNoWaive}</span>}
      <div id={panel} className="wf-runs" hidden={!open}>
        {open && !r.runs && <p className="sm muted">{g.noRuns}</p>}
        {open && r.runs?.map((x, i) => <TrialDetail key={i} n={i + 1} r={x} />)}
      </div>
      {dialog && <ActionDialog key={dialog.n} action={waive} open={dialog.open} onClose={() => { setDialog((x) => x && { ...x, open: false }); }} />}
    </li>
  );
}

/** The stored gate result: each check, and the model tier, which is never run here and never shown as passed. */
export function GatePanel({ kind, name, version, live }: { readonly kind: string; readonly name: string; readonly version: string; readonly live: boolean }) {
  const g = messages.gate;
  const gate = useGate(kind, name, version);
  const label = formatVersion(version);
  let body;
  if (gate.isError && notFound(gate.error)) body = <p className="muted">{g.notRun}</p>;
  else if (gate.isError) body = <ErrorState title={g.loadFailed} onRetry={() => { void gate.refetch(); }} />;
  else if (!gate.data) body = <SkeletonRows label={g.title(label)} />;
  else {
    const { report, stale, at, redTeamStale } = gate.data;
    body = (
      <div className="wf-card">
        {stale === true && <Banner tone="warning" title={g.stale} />}
        <h4 className="wf-h">{g.checks}</h4>
        <ul className="wf-checks" aria-label={g.checks}>
          {report.checks.map((c) => (
            <li key={c.id}>
              <Pill tone={c.ok ? 'verified' : 'danger'}>{c.ok ? g.ok : g.failed}</Pill>
              <span>{g.checkNames[c.id] ?? c.id}</span>
            </li>
          ))}
        </ul>
        {report.warnings !== undefined && report.warnings.length > 0 && (
          <>
            <h4 className="wf-h">{g.warnings}</h4>
            <ul className="wf-checks" aria-label={g.warnings}>
              {report.warnings.map((w) => <li key={w}><Pill tone="warning">{w}</Pill></li>)}
            </ul>
          </>
        )}
        <h4 className="wf-h">{g.modelEvals}</h4>
        <ul className="wf-checks" aria-label={g.modelEvals}>
          <li data-testid="wf-model-evals">
            <Pill tone={g.evalTone[report.modelEval] ?? 'warning'} {...(report.modelEval === 'not_run' ? { icon: 'minus' as const } : {})}>{g.evalNames[report.modelEval] ?? report.modelEval}</Pill>
            <span>{report.modelEval === 'not_run' ? g.modelEvalsNote : report.modelEvalReason !== undefined ? (g.evalReasons[report.modelEvalReason] ?? report.modelEvalReason) : g.evalsRan}</span>
          </li>
          {report.new && report.regression && (
            <li data-testid="wf-classes">
              <span>{g.classes(g.newScenarios, report.new)}</span>
              <span>{g.classes(g.regressions, report.regression)}</span>
            </li>
          )}
          {report.scenarios?.map((s) => <ScenarioRow key={s.id} s={s} />)}
        </ul>
        <RedTeamBlock kind={kind} name={name} version={version} live={live} rows={report.redTeam} guards={report.redTeamRun?.guards === true} status={report.redTeamStatus} blocked={report.redTeamBlocked} stale={redTeamStale} />
        <p className="sm muted">{g.ran(when(at))}</p>
      </div>
    );
  }
  return <Panel title={g.title(label)} actions={gate.data ? <GateBadge status={gate.data.status} /> : undefined}>{body}</Panel>;
}

function RedTeamBlock({ kind, name, version, live, rows, guards, status, blocked, stale }: {
  readonly kind: string; readonly name: string; readonly version: string; readonly live: boolean;
  readonly rows: readonly RedRow[] | undefined; readonly guards: boolean; readonly status: string | undefined; readonly blocked: boolean | undefined; readonly stale: Gate['redTeamStale'];
}) {
  const t = messages.gate.redTeam;
  const can = useCan();
  const [dialog, setDialog] = useState<{ readonly open: boolean; readonly n: number } | null>(null);
  const label = formatVersion(version);
  const again: Action = {
    title: t.runTitle(`${name} ${label}`), consequence: t.runBody(label), confirmLabel: t.runAgain,
    run: async () => { await request(studioEndpoints.redRun, { params: { kind: 'agent', name } }); return t.runQueued(label); },
  };
  const runAgain = kind === 'agent' && live && can('studio.build') && (
    <>
      <Button size="sm" variant="quiet" icon="history" onClick={() => { setDialog((x) => ({ open: true, n: (x?.n ?? 0) + 1 })); }}>{t.runAgain}</Button>
      {dialog && <ActionDialog key={dialog.n} action={again} open={dialog.open} onClose={() => { setDialog((x) => x && { ...x, open: false }); }} />}
    </>
  );
  if (rows === undefined || rows.length === 0) return status === 'not_run' ? <><h4 className="wf-h">{t.title}</h4><p className="muted" data-testid="wf-red-pill">{t.notRun}</p>{runAgain}</> : null;
  const sum = redTeamSummary(rows, blocked);
  return (
    <>
      <h4 className="wf-h">{t.title}</h4>
      <ul className="wf-checks" aria-label={t.title}>
        <li data-testid="wf-red-pill">
          <Pill tone={sum.tone}>{t.pill(sum.held, sum.total, sum.trials, guards)}</Pill>
          {stale?.stale === true && <Pill tone="warning" icon="clock">{t.staleMarker}</Pill>}
          <span className="sm muted">{guards ? t.scope : t.scopePrompt}</span>
        </li>
        {stale?.stale === true && <li data-testid="wf-red-stale"><span className="sm">{t.stale(stale.changed)}</span></li>}
        {rows.map((r) => <RedTeamRow key={r.id} r={r} name={name} version={version} />)}
      </ul>
      {runAgain}
    </>
  );
}

/** Why the improvement loop proposed this version. Shows nothing for a version a person wrote. */
export function ProposalNote({ kind, name, version }: { readonly kind: string; readonly name: string; readonly version: string }) {
  const row = useHistory(kind, name).data?.items.find((r) => r.version === version && r.op === 'propose');
  if (!row) return null;
  const p = messages.proposal;
  return (
    <Panel title={p.title(formatVersion(version))}>
      <p data-testid="wf-proposal"><UntrustedText text={row.reason ?? p.noReason} /></p>
      <p className="sm muted">{p.decide}</p>
    </Panel>
  );
}

const words = (id: string) => { const s = id.replace(/[._]/g, ' '); return s.charAt(0).toUpperCase() + s.slice(1); };
const isWords = (value: JsonValue): value is string => typeof value === 'string' && /^[a-z0-9]+(_[a-z0-9]+)*$/.test(value);
const fieldLabel = (path: string) => formMessages.fields[path] ?? words(path);
const json = (value: JsonValue | undefined) => (value === undefined ? '' : typeof value === 'string' ? value
  : Array.isArray(value) && value.every(isWords) ? value.map(words).join(', ') : JSON.stringify(value));

function ChangeList({ diff }: { readonly diff: Diff }) {
  const c = messages.changes;
  if (diff.changes.length === 0) return <p className="muted">{c.none}</p>;
  return (
    <ul className="wf-changes">
      {diff.changes.map((change, i) => {
        const gone = change.op === 'remove' || (change.after === undefined && change.before !== undefined);
        const fresh = !gone && (change.before === undefined || change.before === null);
        return (
          <li key={`${change.path ?? ''}-${String(i)}`} className="wf-change">
            <span className="wf-change-head"><b>{gone ? c.removed : fresh ? c.added : c.changed}</b> <span>{fieldLabel(change.path ?? '')}</span></span>
            {!fresh && <span className="sm muted">{c.was}: <UntrustedText text={json(change.before)} /></span>}
            {!gone && <span className="sm">{c.now}: <UntrustedText text={json(change.after)} /></span>}
          </li>
        );
      })}
    </ul>
  );
}

/** What a version (or the draft) changes against the live version. The risk comes from the server's code, never from this page. */
export function ChangesPanel({ kind, name, live, to, hasDraft }: {
  readonly kind: string; readonly name: string; readonly live: string | null; readonly to: string; readonly hasDraft: boolean;
}) {
  const c = messages.changes;
  const diff = useDiff(kind, name, hasDraft ? live : null, to);
  const title = live === null || live === to ? c.heading : to === 'draft' ? c.titleDraft(formatVersion(live)) : c.title(formatVersion(to), formatVersion(live));
  let body;
  if (!hasDraft) body = <p className="muted">{c.noDraft}</p>;
  else if (live === null) body = <p className="muted">{c.noLive}</p>;
  else if (live === to) body = <p className="muted">{c.same}</p>;
  else if (diff.isError) body = <ErrorState title={c.loadFailed} onRetry={() => { void diff.refetch(); }} />;
  else if (!diff.data) body = <SkeletonRows label={title} />;
  else body = <ChangeList diff={diff.data} />;
  const risk = diff.data?.risk;
  return (
    <Panel title={title} actions={risk === undefined || live === to ? undefined : <Pill tone={c.riskTone[risk] ?? 'warning'}>{c.risk[risk] ?? c.riskUnknown(risk)}</Pill>}>
      {body}
    </Panel>
  );
}

/** Which live flows lock this specialist. Opening it is a recorded read: going live with the version needs it. */
export function ImpactPanel({ name, version, opened, onOpen }: { readonly name: string; readonly version: string; readonly opened: boolean; readonly onOpen: () => void }) {
  const i = messages.impact;
  const impact = useImpact(name, version, opened);
  let body;
  if (!opened) body = <Button onClick={onOpen}>{i.open}</Button>;
  else if (impact.isError) body = <ErrorState title={i.loadFailed} onRetry={() => { void impact.refetch(); }} />;
  else if (!impact.data) body = <SkeletonRows label={i.loading} />;
  else if (impact.data.flows.length === 0) body = <p>{i.none}</p>;
  else {
    body = (
      <>
        <p>{i.flows(impact.data.flows.length)}</p>
        <ul className="wf-flows">
          {impact.data.flows.map((f) => <li key={`${f.name}-${f.version}`}><span className="mono">{f.name}</span> <span className="mono muted">{formatVersion(f.version)}</span></li>)}
        </ul>
      </>
    );
  }
  return (
    <Panel title={i.title}>
      <div className="wf-card">
        <p className="sm muted">{i.intro(formatVersion(version))}</p>
        {body}
        {opened && impact.data && <p className="sm">{i.seen}</p>}
      </div>
    </Panel>
  );
}

const reasonText = (reason: string | undefined) => {
  if (reason === undefined) return '';
  return (messages.reasons as Readonly<Record<string, string>>)[reason] ?? reason;
};

/** The audit trail of one object: every step, who did it and when. */
export function HistoryPanel({ kind, name }: { readonly kind: string; readonly name: string }) {
  const h = messages.history;
  const history = useHistory(kind, name);
  let body;
  // No transitions yet answers 404: an empty trail, not a failure.
  if (history.isError && !notFound(history.error)) body = <ErrorState title={h.loadFailed} onRetry={() => { void history.refetch(); }} />;
  else if (history.isPending) body = <SkeletonRows label={h.title} />;
  else {
    const rows = [...(history.data?.items ?? [])].reverse();
    const columns: readonly Column<HistoryRow>[] = [
      { id: 'op', header: h.columns.op, cell: (r) => h.ops[r.op] ?? r.op },
      { id: 'version', header: h.columns.version, cell: (r) => <span className="mono">{formatVersion(r.version)}</span> },
      { id: 'actor', header: h.columns.actor, cell: (r) => <span className="wf-nowrap"><Person id={r.actor} /></span> },
      { id: 'at', header: h.columns.at, cell: (r) => <span className="wf-nowrap">{when(r.at)}</span> },
      { id: 'reason', header: h.columns.reason, cell: (r) => <UntrustedText text={reasonText(r.reason)} /> },
    ];
    body = <Table label={h.tableLabel} columns={columns} rows={rows} getRowId={(r) => String(r.seq)} empty={<p className="wf-pad muted">{h.none}</p>} />;
  }
  return (
    <Panel title={h.title} body="flat" {...(history.data?.next ? { footer: <span className="sm muted">{h.more}</span> } : {})}>
      {body}
    </Panel>
  );
}
