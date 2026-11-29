import { useState } from 'react';
import { isApiError, type Proposal, type ProposalChange } from '@/api';
import { Banner, Button, Link, Pill, UntrustedText, useToast } from '@/ui';
import { messages as m } from '../messages';
import { isDown, useAccept } from '../queries';

const CLIP = 200;
const show = (value: unknown): string => {
  const text = typeof value === 'string' ? value : JSON.stringify(value);
  return text.length > CLIP ? `${text.slice(0, CLIP)}...` : text;
};

function Change({ change, id, checked, onToggle, open }: { readonly change: ProposalChange; readonly id: string; readonly checked: boolean; readonly onToggle: () => void; readonly open: boolean }) {
  const label = change.path ?? change.id;
  const kind = change.removed === true ? m.removed : change.before === undefined || change.before === null ? m.added : m.changed;
  return (
    <li className="builder-change">
      <label htmlFor={id}>
        {open && <input id={id} type="checkbox" checked={checked} onChange={onToggle} />}
        <b>{kind}</b> <UntrustedText text={label} />
        {change.risk === 'R1' && <> <Pill tone="warning">{m.risk.raising}</Pill></>}
      </label>
      {change.before !== undefined && change.before !== null && <div className="xs muted">{m.was}: <UntrustedText text={show(change.before)} /></div>}
      {change.removed !== true && change.after !== undefined && <div className="xs">{m.now}: <UntrustedText text={show(change.after)} /></div>}
    </li>
  );
}

/** The chat turn that puts a saved proposal back: the assistant proposes the reverse, through the same gates. */
export function undoText(p: Proposal): string {
  const steps = p.diff.changes.map((c) => {
    const path = c.path ?? c.id;
    return c.removed === true ? m.undoStep.restore(path) : c.before === undefined || c.before === null ? m.undoStep.remove(path) : m.undoStep.back(path, show(JSON.stringify(c.before)));
  });
  return m.undoMessage(p.name, steps).slice(0, 2000);
}

export function ProposalCard({ sid, proposal, onDown, onUndo, undoBusy = false }: {
  readonly sid: string; readonly proposal: Proposal; readonly onDown: (error: unknown) => void;
  readonly onUndo?: (text: string) => void; readonly undoBusy?: boolean;
}) {
  const toast = useToast();
  const accept = useAccept(sid, proposal.id);
  const [picked, setPicked] = useState<ReadonlySet<string>>(() => new Set(proposal.diff.changes.map((c) => c.id)));
  const [failure, setFailure] = useState<{ readonly text: string; readonly ref: string | undefined } | null>(null);
  const open = proposal.status === 'staged';
  const walk = proposal.diff.walk;

  const fail = (error: unknown) => {
    if (isDown(error)) { onDown(error); return; }
    const status = isApiError(error) ? error.status : undefined;
    const text = status === 412 ? m.stale : status === 409 ? m.conflict : status === 400 ? m.invalidSave : m.acceptFailed;
    setFailure({ text, ref: isApiError(error) ? error.ref : undefined });
  };
  const toggle = (id: string) => { setPicked((now) => { const next = new Set(now); if (!next.delete(id)) next.add(id); return next; }); };

  return (
    <article className="builder-proposal" aria-labelledby={`${proposal.id}-h`}>
      <header className="row">
        <h3 id={`${proposal.id}-h`}>{m.proposalHeading}<UntrustedText text={proposal.name} /></h3>
        <Pill tone={proposal.riskRaising ? 'warning' : 'verified'}>{proposal.riskRaising ? m.risk.raising : m.risk.low}</Pill>
        <Pill tone={proposal.status === 'invalid' ? 'danger' : proposal.status === 'staged' ? 'unverified' : 'verified'}>{m.status[proposal.status]}</Pill>
      </header>
      <div className="row">
        <Button size="sm" onClick={() => { void navigator.clipboard.writeText(JSON.stringify(proposal.diff, null, 2)).then(() => { toast.push({ tone: 'info', title: m.copied }); }); }}>{m.copy}</Button>
      </div>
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
      {failure !== null && (
        <Banner tone="danger" title={failure.text}>{failure.ref !== undefined && m.ref(failure.ref)}</Banner>
      )}
      {proposal.status === 'accepted' && (
        <div className="row">
          {proposal.kind === 'flow' && <Link to={`/flows/${encodeURIComponent(proposal.name)}`}>{m.review(proposal.name)}</Link>}
          {onUndo !== undefined && (
            <Button size="sm" icon="undo" {...(undoBusy ? { disabledReason: m.busyError } : {})} onClick={() => { onUndo(undoText(proposal)); }}>{m.undo}</Button>
          )}
        </div>
      )}
      {open && (
        <>
          <p className="sm muted">{m.saveNote}</p>
          <div className="row">
            <Button
              variant="primary"
              loading={accept.isPending}
              {...(picked.size === 0 ? { disabledReason: m.pickOne } : {})}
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
