import { useEffect, useId, useRef, useState } from 'react';
import { endpoints, isApiError, request } from '@/api';
import { Banner, Button, Dialog, DialogBody, DialogFooter, ErrorState, Pill, SkeletonRows } from '@/ui';
import { messages as m } from './messages';
import { useTransfer, useTransferTargets } from './queries';

/** A minute: the server's Retry-After after too many transfers. */
const LIMIT_MS = 60_000;

interface TransferDialogProps {
  readonly open: boolean;
  /** The escalation this agent holds. */
  readonly eid: string;
  readonly onClose: () => void;
  /** The call has ended, as the desk knows it: a refused queue read then says so. */
  readonly ended?: boolean;
  /** The call moved. `name` is the queue's name, or null when the server did not say. */
  readonly onTransferred: (name: string | null) => void;
}

interface Problem { readonly kind: 'failed' | 'limited' | 'unknown'; readonly body: string }

function problemOf(error: unknown): Problem {
  const code = isApiError(error) ? error.code : undefined;
  // A request that may have reached the server (no answer, or one that cannot be read) has an unknown result: a retry is safe.
  if (code === 'outcome_unknown' || (isApiError(error) && (error.kind === 'network' || error.kind === 'timeout' || error.kind === 'shape'))) return { kind: 'unknown', body: m.transfer.unknown.body };
  if (isApiError(error) && error.status === 429) return { kind: 'limited', body: m.transfer.limited.body };
  return { kind: 'failed', body: (code === undefined ? undefined : m.transfer.failed.bodies[code]) ?? m.transfer.failed.fallback };
}

/**
 * Picks one of the other queues and moves the call there. The request, its answer and the hand-off to the desk live here, above the
 * dialog's own content, so the desk hears the answer even if the dialog is gone. The dialog cannot be closed while the request runs.
 */
export function TransferDialog({ open, eid, ended = false, onClose, onTransferred }: TransferDialogProps) {
  const sending = useRef(false); // synchronous: a second click in the same tick must not send a second request
  const move = useTransfer(eid, onTransferred, () => { sending.current = false; });
  const problem = move.isError ? problemOf(move.error) : undefined;
  const kind = problem?.kind;
  const lockedQid = kind === 'unknown' ? move.variables : undefined;
  const { reset } = move;

  useEffect(() => {
    if (kind !== 'limited') return;
    const timer = setTimeout(reset, LIMIT_MS);
    return () => { clearTimeout(timer); };
  }, [kind, reset]);
  useEffect(() => { if (!open && kind === 'failed') reset(); }, [open, kind, reset]); // a refusal is cleared when the dialog closes, never while it is showing

  /** Where the call really is, after an answer that was lost: if it moved, the desk goes to wrap-up. */
  const reconcile = () => {
    request(endpoints.agentMine).then((mine) => {
      reset();
      if (mine.open?.transferred) onTransferred(mine.open.transferredTo);
    }, () => undefined);
  };
  const close = () => {
    if (move.isPending) return;
    if (kind === 'unknown') reconcile();
    onClose();
  };
  const submit = (qid: string) => {
    if (sending.current) return;
    sending.current = true;
    move.mutate(qid);
  };

  return (
    <Dialog open={open} onClose={close} title={m.transfer.title}>
      <TransferForm eid={eid} ended={ended} problem={problem} lockedQid={lockedQid} pending={move.isPending} onSubmit={submit} onClose={close} />
    </Dialog>
  );
}

interface FormProps {
  readonly eid: string;
  readonly ended: boolean;
  readonly problem: Problem | undefined;
  readonly lockedQid: string | undefined;
  readonly pending: boolean;
  readonly onSubmit: (qid: string) => void;
  readonly onClose: () => void;
}

function TransferForm({ eid, ended, problem, lockedQid, pending, onSubmit, onClose }: FormProps) {
  const targets = useTransferTargets(eid);
  const [picked, setPicked] = useState<string | undefined>(lockedQid);
  const first = useRef<HTMLInputElement | null>(null);
  const lockId = useId();
  const queues = targets.data?.queues ?? [];
  const qid = lockedQid ?? picked;
  const chosen = queues.find((q) => q.qid === qid && q.open && q.staffed);

  // The first control gets focus once the queues are there (the dialog itself opens on Keep the call while they load).
  const loaded = targets.isSuccess;
  useEffect(() => { if (loaded) first.current?.focus(); }, [loaded]);

  const reason = problem?.kind === 'limited' ? m.transfer.limitedReason : queues.length === 0 ? m.transfer.nothing : chosen === undefined ? m.transfer.pick : undefined;
  const banner = problem && (problem.kind === 'unknown' ? m.transfer.unknown.title : problem.kind === 'limited' ? m.transfer.limited.title : m.transfer.failed.title);

  let list;
  if (targets.isPending) {
    list = <SkeletonRows label={m.transfer.loading} rows={3} columns={[30, 20]} />;
  } else if (targets.isError) {
    const early = isApiError(targets.error) && targets.error.status === 409; // the call is not (or no longer) live for this agent
    const text = early ? (ended ? m.transfer.ended : m.transfer.notConnected) : m.transfer.loadFailed;
    list = <ErrorState title={text.title} onRetry={() => { void targets.refetch(); }}>{text.body}</ErrorState>;
  } else if (queues.length === 0) {
    list = <p className="sm">{m.transfer.empty}</p>;
  } else {
    const hookId = queues.find((q) => q.open && q.staffed)?.qid;
    list = (
      <div role="group" aria-label={m.transfer.group} className="col g2 tq-list">
        {lockedQid !== undefined && <p className="sm" id={lockId}>{m.transfer.locked}</p>}
        {queues.map((q) => {
          const why = !q.open ? m.transfer.closed : !q.staffed ? m.transfer.nobody : undefined;
          const lockedOut = lockedQid !== undefined && q.qid !== lockedQid;
          const unavailable = why !== undefined || lockedOut;
          const reasonId = `tq-${q.qid}-why`;
          return (
            <label key={q.qid} className={unavailable ? 'tq-opt off' : 'tq-opt'}>
              <input
                type="radio"
                name="transfer-queue"
                value={q.qid}
                checked={qid === q.qid}
                aria-disabled={unavailable || undefined}
                aria-describedby={why !== undefined ? reasonId : lockedOut ? lockId : undefined}
                ref={q.qid === hookId ? first : undefined}
                onChange={() => { if (!unavailable) setPicked(q.qid); }}
              />
              <span className="tq-name">{q.name} <span className="mono xs muted">{q.qid}</span></span>
              {why !== undefined ? <Pill tone="unverified" icon="minus"><span id={reasonId}>{why}</span></Pill> : <span className="sm muted">{m.transfer.available}</span>}
            </label>
          );
        })}
      </div>
    );
  }

  return (
    <>
      <DialogBody>
        <p>{m.transfer.lead}</p>
        <p className="sm">{m.transfer.consequence}</p>
        {problem && banner && <Banner tone="danger" title={banner}>{problem.body}</Banner>}
        {pending && <p role="status" className="sm">{m.transfer.working}</p>}
        {list}
      </DialogBody>
      <DialogFooter>
        <Button {...(pending ? { disabledReason: m.transfer.waitReason } : {})} onClick={onClose}>{m.transfer.keep}</Button>
        <Button variant="primary" loading={pending} {...(reason === undefined ? {} : { disabledReason: reason })} onClick={() => { if (chosen) onSubmit(chosen.qid); }}>
          {pending ? m.transfer.busy : problem?.kind === 'unknown' ? m.transfer.retry : m.transfer.confirm}
        </Button>
      </DialogFooter>
    </>
  );
}
