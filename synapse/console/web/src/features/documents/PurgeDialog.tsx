import { Fragment, useRef, useState } from 'react';
import { Banner, Button, Dialog, DialogBody, DialogFooter, Field, HoldToConfirm, Input, Select, SkeletonRows, useMediaQuery } from '@/ui';
import { Failure } from './Failure';
import { messages as m } from './messages';
import { newRequestId, PURGE_REASONS, useConfirmPurge, useDryRun, type PurgeReason } from './queries';
import { ManualNotice, PurgeResult } from './PurgeResult';

const reasonOptions = PURGE_REASONS.map((value) => ({ value, label: m.purge.reasons[value] }));

/** Two steps: see what a purge would remove (a dry run, run on its own), then type the name and hold to confirm. */
export function PurgeDialog({ id, onClose }: { readonly id: string; readonly onClose: () => void }) {
  const [reason, setReason] = useState<PurgeReason>('retention');
  const [step, setStep] = useState<1 | 2>(1);
  const [typed, setTyped] = useState('');
  const [returned, setReturned] = useState(false);
  const purge = useConfirmPurge(id);
  const dry = useDryRun(id, reason, purge.data === undefined);
  const still = useMediaQuery('(prefers-reduced-motion: reduce)');
  // The ref blocks a second hold or click before the request state renders.
  const sent = useRef(false);
  // One id per confirm: a retry after a timeout is the same purge to the server. A new one starts only after Back or a new reason.
  const requestId = useRef('');
  requestId.current ||= newRequestId();   // made once, not on every render
  const plan = dry.data;
  const finished = purge.data?.providers.every((p) => p.state === 'complete' || p.state === 'not_held') === true && purge.data.manual.length === 0;
  const problem = plan?.providers.find((p) => p.error !== undefined)?.error;
  const notReady = dry.isError || dry.isFetching || plan === undefined || !plan.ready || problem !== undefined;
  const fire = () => {
    if (sent.current || typed.trim() !== id) return;
    sent.current = true;
    purge.mutate({ reason, purge_request_id: requestId.current }, { onSettled: () => { sent.current = false; } });
  };
  const scrubbed = plan?.host.scrubbed_answers ?? false;
  const blocked = purge.isPending ? m.purge.busy : typed.trim() !== id ? m.purge.mismatch : undefined;

  return (
    <Dialog open title={m.purge.title} tone="danger" onClose={onClose}>
      {purge.data !== undefined ? (
        <Fragment key="done">
          <DialogBody>
            <Banner tone={finished ? 'verified' : 'warning'} title={finished ? m.purge.doneTitle : m.purge.movingTitle} />
            <PurgeResult p={purge.data} />
          </DialogBody>
          <DialogFooter><Button variant="primary" autoFocus onClick={onClose}>{m.purge.close}</Button></DialogFooter>
        </Fragment>
      ) : step === 1 ? (
        <Fragment key="check">
          <DialogBody>
            <Field label={m.purge.reason}>{(f) => <Select {...f} value={reason} onValueChange={(v) => { setReason(v as PurgeReason); requestId.current = newRequestId(); }} options={reasonOptions} />}</Field>
            <div aria-live="polite">
            {dry.isError && <Failure error={dry.error} fallback={m.purge.failedTitle} />}
            {plan === undefined && !dry.isError && <SkeletonRows label={m.purge.checking} />}
            {plan !== undefined && (
              <>
                <p className="sm muted">{m.purge.plan}</p>
                <dl className="dc-kv">
                  {plan.providers.map((p) => (
                    <div key={p.provider} className="dc-prov">
                      <dt className="mono">{m.sync.providerLabel(p.provider)}</dt>
                      <dd>
                        <ul className="dc-list sm">
                          {p.artifacts.map((a) => <li key={`a-${a.store}`} className="mono">{m.purge.line(m.purge.artifacts, m.purge.store(a.store, String(a.count)))}</li>)}
                          {p.editions.length > 0 && <li className="mono">{m.purge.line(m.purge.editions, p.editions.join(', '))}</li>}
                          {p.caches.map((c) => <li key={`c-${c.store}`} className="mono">{m.purge.line(m.purge.caches, m.purge.store(c.store, String(c.count)))}</li>)}
                          {p.purge_complete_days !== undefined && <li>{m.purge.within(p.purge_complete_days)}</li>}
                          {p.backup_retention_days !== undefined && <li>{m.purge.backups(p.backup_retention_days)}</li>}
                          {p.error !== undefined && <li><Banner tone="danger" title={m.purge.providerError(p.error)} /></li>}
                        </ul>
                      </dd>
                    </div>
                  ))}
                </dl>
                <p className="sm mono">{m.purge.host(plan.host.files, plan.host.answers, plan.host.scrubbed_answers)}</p>
                {plan.manual.length > 0 && <ManualNotice names={plan.manual} />}
              </>
            )}
            </div>
            {plan !== undefined && !plan.ready && <Banner tone="warning" title={m.purge.notReady} />}
          </DialogBody>
          <DialogFooter>
            <Button onClick={onClose}>{m.purge.cancel}</Button>
            <Button variant="primary" onClick={() => { setStep(2); }} {...(returned ? { autoFocus: true } : {})} {...(notReady ? { disabledReason: dry.isFetching ? m.purge.checking : m.purge.waiting } : {})}>{m.purge.cont}</Button>
          </DialogFooter>
        </Fragment>
      ) : (
        <Fragment key="confirm">
          <DialogBody>
            <p>{m.purge.consequence(scrubbed, plan?.manual ?? [])}</p>
            {purge.isError && <Failure error={purge.error} fallback={m.purge.fallback} />}
            {!still && <p className="sm muted">{m.purge.holdHint}</p>}
            <Field label={<>{m.purge.typeLabel}: <span className="mono">{id}</span></>} hint={m.purge.typeHint}>
              {(f) => <Input {...f} autoFocus autoComplete="off" autoCapitalize="off" spellCheck={false} value={typed} onChange={(e) => { setTyped(e.target.value); }} />}
            </Field>
          </DialogBody>
          <DialogFooter>
            <Button onClick={() => { setStep(1); setTyped(''); setReturned(true); requestId.current = newRequestId(); purge.reset(); }}>{m.purge.back}</Button>
            {still
              ? <Button variant="danger-solid" loading={purge.isPending} onClick={fire} {...(blocked === undefined ? {} : { disabledReason: blocked })}>{m.purge.confirm}</Button>
              : <HoldToConfirm onConfirm={fire} label={m.purge.hold} disabledReason={blocked} />}
          </DialogFooter>
        </Fragment>
      )}
    </Dialog>
  );
}
