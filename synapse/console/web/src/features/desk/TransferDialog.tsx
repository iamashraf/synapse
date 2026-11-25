import { useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError } from '@/api';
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
  /** The call moved. `name` is the queue's name, or null when the server did not say. */
  readonly onTransferred: (name: string | null) => void;
}

type Problem = 'failed' | 'limited' | 'unknown';

/** Picks one of the other queues and moves the call there. The dialog stays open under any refusal: the agent still has the customer. */
export function TransferDialog({ open, eid, onClose, onTransferred }: TransferDialogProps) {
  return (
    <Dialog open={open} onClose={onClose} title={m.transfer.title}>
      <TransferForm eid={eid} onClose={onClose} onTransferred={onTransferred} />
    </Dialog>
  );
}

function TransferForm({ eid, onClose, onTransferred }: Omit<TransferDialogProps, 'open'>) {
  const client = useQueryClient();
  const targets = useTransferTargets(eid);
  const transfer = useTransfer(eid);
  const [qid, setQid] = useState<string | undefined>();
  const [problem, setProblem] = useState<{ kind: Problem; body: string } | undefined>();
  const sending = useRef(false); // synchronous: a second click in the same tick must not send a second request
  const first = useRef<HTMLInputElement | null>(null);
  const queues = targets.data?.queues ?? [];

  // The first control gets focus once the queues are there (the dialog itself opens on Keep the call while they load).
  const loaded = targets.isSuccess;
  useEffect(() => { if (loaded) first.current?.focus(); }, [loaded]);

  useEffect(() => {
    if (problem?.kind !== 'limited') return;
    const timer = setTimeout(() => { setProblem(undefined); }, LIMIT_MS);
    return () => { clearTimeout(timer); };
  }, [problem]);

  const submit = () => {
    if (sending.current || qid === undefined) return;
    sending.current = true;
    setProblem(undefined);
    transfer.mutate(qid, {
      onSuccess: (out) => { onTransferred(out.name); },
      onError: (error) => {
        const code = isApiError(error) ? error.code : undefined;
        // A request that may have reached the server (no answer, or one that cannot be read) has an unknown result: a retry is safe.
        const unknown = code === 'outcome_unknown' || (isApiError(error) && (error.kind === 'network' || error.kind === 'timeout' || error.kind === 'shape'));
        if (unknown) setProblem({ kind: 'unknown', body: m.transfer.unknown.body });
        else if (isApiError(error) && error.status === 429) setProblem({ kind: 'limited', body: m.transfer.limited.body });
        else setProblem({ kind: 'failed', body: (code === undefined ? undefined : m.transfer.failed.bodies[code]) ?? m.transfer.failed.fallback });
        if (code === 'target_unavailable' || code === 'bad_target') { setQid(undefined); void client.invalidateQueries({ queryKey: apiQuery(endpoints.agentTransferTargets, { params: { eid } }).queryKey }); }
      },
      onSettled: () => { sending.current = false; },
    });
  };

  const reason = problem?.kind === 'limited' ? m.transfer.limitedReason : queues.length === 0 ? m.transfer.nothing : qid === undefined ? m.transfer.pick : undefined;
  const banner = problem && (problem.kind === 'unknown' ? m.transfer.unknown.title : problem.kind === 'limited' ? m.transfer.limited.title : m.transfer.failed.title);

  let list;
  if (targets.isPending) {
    list = <SkeletonRows label={m.transfer.loading} rows={3} columns={[30, 20]} />;
  } else if (targets.isError) {
    list = <ErrorState title={m.transfer.loadFailed.title} onRetry={() => { void targets.refetch(); }}>{m.transfer.loadFailed.body}</ErrorState>;
  } else if (queues.length === 0) {
    list = <p className="sm">{m.transfer.empty}</p>;
  } else {
    const hookId = queues.find((q) => q.open && q.staffed)?.qid;
    list = (
      <div role="group" aria-label={m.transfer.group} className="col g2 tq-list">
        {queues.map((q) => {
          const why = !q.open ? m.transfer.closed : !q.staffed ? m.transfer.nobody : undefined;
          const unavailable = why !== undefined;
          const reasonId = `tq-${q.qid}-why`;
          return (
            <label key={q.qid} className={unavailable ? 'tq-opt off' : 'tq-opt'}>
              <input
                type="radio"
                name="transfer-queue"
                value={q.qid}
                checked={qid === q.qid}
                aria-disabled={unavailable || undefined}
                aria-describedby={unavailable ? reasonId : undefined}
                ref={q.qid === hookId ? first : undefined}
                onChange={() => { if (!unavailable) setQid(q.qid); }}
              />
              <span className="tq-name">{q.name} <span className="mono xs muted">{q.qid}</span></span>
              {unavailable ? <Pill tone="locked"><span id={reasonId}>{why}</span></Pill> : <Pill tone="verified">{m.transfer.available}</Pill>}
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
        {list}
      </DialogBody>
      <DialogFooter>
        <Button onClick={onClose}>{m.transfer.keep}</Button>
        <Button variant="primary" loading={transfer.isPending} {...(reason === undefined ? {} : { disabledReason: reason })} onClick={submit}>
          {transfer.isPending ? m.transfer.busy : problem?.kind === 'unknown' ? m.transfer.retry : m.transfer.confirm}
        </Button>
      </DialogFooter>
    </>
  );
}
