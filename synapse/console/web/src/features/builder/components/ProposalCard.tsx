import { useState } from 'react';
import { isApiError, type Proposal, type ProposalChange } from '@/api';
import { Banner, Button, Link, Pill, UntrustedText, href, useToast } from '@/ui';
import { DraftReview } from './DraftReview';
import { messages as m } from '../messages';
import { isDown, useAccept } from '../queries';
import { typedChanges } from '../useVoiceAutoSave';
import '../builder.css';

const CLIP = 200;
const show = (value: unknown): string => {
  const text = typeof value === 'string' ? value : JSON.stringify(value);
  return text.length > CLIP ? `${text.slice(0, CLIP)}...` : text;
};

type Step = Readonly<Record<string, unknown>>;
const isObject = (v: unknown): v is Step => typeof v === 'object' && v !== null && !Array.isArray(v);

/** The steps a change at `steps` or `steps.<name>` holds, or null when the value is not made of steps. */
function stepsOf(path: string, value: unknown): [string, Step][] | null {
  const [root, name, deeper] = path.split('.');
  if (root !== 'steps' || deeper !== undefined) return null;
  const entries = name === undefined ? (isObject(value) ? Object.entries(value) : []) : [[name, value] as const];
  return entries.length > 0 && entries.every((e): e is [string, Step] => isObject(e[1]) && typeof e[1]['type'] === 'string') ? entries : null;
}

const describe = (step: Step): string => {
  const parts = [String(step['type'])];
  for (const key of ['agent', 'tool', 'tools', 'action', 'queue', 'next'] as const) {
    const v = step[key];
    if (typeof v === 'string') parts.push(`${m.stepFields[key]} ${v}`);
    else if (Array.isArray(v) && v.length > 0) parts.push(`${m.stepFields[key]} ${v.join(', ')}`);
  }
  const exits = isObject(step['on']) ? Object.entries(step['on']).map(([when, to]) => `${when} to ${String(to)}`) : [];
  if (exits.length > 0) parts.push(`${m.stepFields.on} ${exits.join(', ')}`);
  return parts.join(' · ');
};

function Value({ title, path, value }: { readonly title: string; readonly path: string; readonly value: unknown }) {
  const steps = stepsOf(path, value);
  if (steps === null) return <>{title}: <UntrustedText text={show(value)} /></>;
  return (
    <>
      {title}:
      <ul className="builder-steps">
        {steps.map(([name, step]) => <li key={name}><UntrustedText text={`${name}: ${describe(step)}`} /></li>)}
      </ul>
      <details>
        <summary>{m.showSource}</summary>
        <pre className="builder-draft-body" tabIndex={0}><UntrustedText text={JSON.stringify(value, null, 2)} /></pre>
      </details>
    </>
  );
}

function Change({ change, id, checked, onToggle, open }: { readonly change: ProposalChange; readonly id: string; readonly checked: boolean; readonly onToggle: () => void; readonly open: boolean }) {
  const label = change.path ?? change.id;
  const kind = change.op === 'remove' ? m.removed : change.before === undefined || change.before === null ? m.added : m.changed;
  return (
    <li className="builder-change">
      <label htmlFor={id}>
        {open && <input id={id} type="checkbox" checked={checked} onChange={onToggle} />}
        <b>{kind}</b> <UntrustedText text={label} />
        {change.risk === 'R1' && <> <Pill tone="warning">{m.risk.raising}</Pill></>}
      </label>
      {change.before !== undefined && change.before !== null && <div className="xs muted"><Value title={m.was} path={label} value={change.before} /></div>}
      {change.op !== 'remove' && change.after !== undefined && <div className="xs"><Value title={m.now} path={label} value={change.after} /></div>}
    </li>
  );
}

/** The chat turn that puts a saved proposal back: the assistant proposes the reverse, through the same gates.
 * Null when a value would have to be cut (over 200 characters, or the turn over 2000): a cut value would be restored wrong. */
export function undoText(p: Proposal): string | null {
  const steps = [];
  for (const c of p.diff.changes) {
    const path = c.path ?? c.id;
    const was = c.before === undefined || c.before === null ? null : JSON.stringify(c.before);
    if (was !== null && was.length > CLIP) return null;
    steps.push(c.op === 'remove' ? m.undoStep.restore(path) : was === null ? m.undoStep.remove(path) : m.undoStep.back(path, was));
  }
  const text = m.undoMessage(p.name, steps);
  return text.length > 2000 ? null : text;
}

export function ProposalCard({ sid, proposal, onDown, onUndo, undoBusy = false, plain = false, blockedReason }: {
  readonly sid: string; readonly proposal: Proposal; readonly onDown: (error: unknown) => void;
  readonly onUndo?: (text: string, onError: (error: unknown) => void) => void; readonly undoBusy?: boolean;
  readonly plain?: boolean;
  readonly blockedReason?: string | undefined;
}) {
  const toast = useToast();
  const accept = useAccept(sid, proposal.id);
  const [picked, setPicked] = useState<ReadonlySet<string>>(() => new Set(proposal.diff.changes.map((c) => c.id)));
  const [failure, setFailure] = useState<{ readonly text: string; readonly ref: string | undefined } | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const open = proposal.status === 'staged';
  const walk = proposal.diff.walk;
  const undoable = proposal.status === 'accepted' ? undoText(proposal) : null;
  const deps = proposal.draftDeps ?? [];
  const typed = open ? typedChanges(proposal) : [];

  const fail = (error: unknown) => {
    if (isDown(error)) { onDown(error); return; }
    const status = isApiError(error) ? error.status : undefined;
    const text = status === 412 ? m.stale : status === 410 ? m.expired : status === 409 ? m.conflict : status === 400 ? m.invalidSave : m.acceptFailed;
    setFailure({ text, ref: isApiError(error) ? error.ref : undefined });
  };
  const toggle = (id: string) => { setPicked((now) => { const next = new Set(now); if (!next.delete(id)) next.add(id); return next; }); };

  return (
    <article className="builder-proposal" aria-labelledby={`${proposal.id}-h`}>
      <header className="row">
        <h3 id={`${proposal.id}-h`}>{m.proposalHeading}<UntrustedText text={proposal.name} /></h3>
        {(!plain || proposal.riskRaising) && <Pill tone={proposal.riskRaising ? 'warning' : 'verified'}>{proposal.riskRaising ? m.risk.raising : m.risk.low}</Pill>}
        {!plain && <Pill tone={proposal.status === 'invalid' ? 'danger' : proposal.status === 'staged' ? 'unverified' : 'verified'}>{m.status[proposal.status]}</Pill>}
      </header>
      {!plain && (
        <div className="row">
          <Button size="sm" onClick={() => { void navigator.clipboard.writeText(JSON.stringify(proposal.diff, null, 2)).then(() => { toast.push({ tone: 'info', title: m.copied }); }, () => { toast.push({ tone: 'danger', title: m.copyFailed }); }); }}>{m.copy}</Button>
        </div>
      )}
      <fieldset>
        <legend className="sm">{m.changesLegend}</legend>
        <ul className="builder-changes">
          {proposal.diff.changes.map((change) => (
            <Change key={change.id} change={change} id={`${proposal.id}-${change.id}`} open={open} checked={picked.has(change.id)} onToggle={() => { toggle(change.id); }} />
          ))}
        </ul>
      </fieldset>
      {walk !== undefined && (
        <p className="sm">
          {m.walk(walk.edgesCovered, walk.edges)} {walk.issues.length > 0 && m.walkProblems(walk.issues.length)}
        </p>
      )}
      {deps.length > 0 && (
        <ul className="builder-deps">
          {deps.map((d) => (
            <li key={`${d.kind}-${d.name}`}><UntrustedText text={`${d.kind} ${d.name}`} /> <Pill tone="unverified">{m.draftDep}</Pill></li>
          ))}
        </ul>
      )}
      {typed.length > 0 && <Banner tone="warning" title={m.typedNote(typed.join(', '))} />}
      {proposal.issues.length > 0 && (
        <Banner tone="danger" title={m.issuesTitle}>
          <ul>
            {proposal.issues.map((issue, i) => (
              <li key={`${issue.code}-${String(i)}`}>
                {m.reasons[issue.code] !== undefined && <>{m.reasons[issue.code]} </>}
                <UntrustedText text={issue.message} /> <code className="xs">{issue.code}</code>
              </li>
            ))}
          </ul>
        </Banner>
      )}
      {proposal.status === 'accepted' && !plain && (
        <p className="sm"><Link to={href('/workflows/:kind/:name', { kind: proposal.kind, name: proposal.name })}>{m.openInWorkflows}</Link> {m.openInWorkflowsNote}</p>
      )}
      {!plain && proposal.kind === 'flow' && proposal.status !== 'invalid' && (
        <p className="sm"><Link to={href('/builder/flows/:name', { name: proposal.name })}>{m.openInWorkspace}</Link></p>
      )}
      {failure !== null && (
        <Banner tone="danger" title={failure.text}>{failure.ref !== undefined && m.ref(failure.ref)}</Banner>
      )}
      {proposal.status === 'accepted' && (
        <div className="row">
          {!plain && <Button size="sm" aria-expanded={reviewing} onClick={() => { setReviewing((r) => !r); }}>{reviewing ? m.reviewClose : m.reviewOpen}</Button>}
          {onUndo !== undefined && (
            <Button
              size="sm"
              icon="undo"
              {...(undoable === null ? { disabledReason: m.undoTooLong } : undoBusy ? { disabledReason: m.busyError } : {})}
              onClick={() => {
                if (undoable === null) return;
                setFailure(null);
                onUndo(undoable, (e) => { if (isDown(e)) onDown(e); else setFailure({ text: m.undoFailed, ref: isApiError(e) ? e.ref : undefined }); });
              }}
            >
              {m.undo}
            </Button>
          )}
        </div>
      )}
      {reviewing && <DraftReview kind={proposal.kind} name={proposal.name} />}
      {open && (
        <>
          {!plain && <p className="sm muted">{m.saveNote}</p>}
          <div className="row">
            <Button
              variant="primary"
              loading={accept.isPending}
              {...(blockedReason !== undefined ? { disabledReason: blockedReason } : picked.size === 0 ? { disabledReason: m.pickOne } : {})}
              onClick={() => {
                setFailure(null);
                accept.mutate({ changeIds: [...picked], baseRev: proposal.baseRev }, {
                  onSuccess: () => { toast.push({ tone: 'success', title: m.accepted, body: m.acceptedBody }); },
                  onError: fail,
                });
              }}
            >
              {accept.isPending ? m.acceptBusy : m.accept}
            </Button>
          </div>
        </>
      )}
    </article>
  );
}
