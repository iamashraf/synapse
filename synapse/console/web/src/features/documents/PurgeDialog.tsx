import { useRef, useState } from 'react';
import { Banner, Button, Dialog, DialogBody, DialogFooter, Field, HoldToConfirm, Input, Select, SkeletonRows, useMediaQuery } from '@/ui';
import { Failure } from './Failure';
import { messages as m } from './messages';
import { PURGE_REASONS, useConfirmPurge, useDryRun, type PurgeReason } from './queries';
import { ManualNotice, PurgeResult } from './PurgeResult';

const reasonOptions = PURGE_REASONS.map((value) => ({ value, label: m.purge.reasons[value] }));

/** Two steps: see what a purge would remove (a dry run, run on its own), then type the name and hold to confirm. */
export function PurgeDialog({ id, onClose }: { readonly id: string; readonly onClose: () => void }) {
  const [reason, setReason] = useState<PurgeReason>('retention');
  const [step, setStep] = useState<1 | 2>(1);
  const [typed, setTyped] = useState('');
  const purge = useConfirmPurge(id);
  const dry = useDryRun(id, reason, purge.data === undefined);
  const still = useMediaQuery('(prefers-reduced-motion: reduce)');
  // The ref blocks a second hold or click before the request state renders.
  const sent = useRef(false);
  const plan = dry.data;
  const problem = plan?.providers.find((p) => p.error !== undefined)?.error;
  const notReady = dry.isError || dry.isFetching || plan === undefined || !plan.ready || problem !== undefined;
  const fire = () => {
    if (sent.current || typed.trim() !== id) return;
    sent.current = true;
    purge.mutate(reason, { onSettled: () => { sent.current = false; } });
  };
  const blocked = purge.isPending ? m.purge.busy : typed.trim() !== id ? m.purge.mismatch : undefined;

  return (
    <Dialog open title={m.purge.title} tone="danger" onClose={onClose}>
      {purge.data !== undefined ? (
        <>
          <DialogBody>
            <Banner tone="verified" title={m.purge.doneTitle} />
            <PurgeResult p={purge.data} />
          </DialogBody>
          <DialogFooter><Button variant="primary" onClick={onClose}>{m.purge.close}</Button></DialogFooter>
        </>
      ) : step === 1 ? (
        <>
          <DialogBody>
            <Field label={m.purge.reason}>{(f) => <Select {...f} value={reason} onValueChange={(v) => { setReason(v as PurgeReason); }} options={reasonOptions} />}</Field>
            {dry.isError && <Failure error={dry.error} fallback={m.purge.failedTitle} />}
            {plan === undefined && !dry.isError && <SkeletonRows label={m.purge.checking} />}
            {plan !== undefined && (
              <div aria-live="polite">
                <p className="sm muted">{m.purge.plan}</p>
                <dl className="dc-kv">
                  {plan.providers.map((p) => (
                    <div key={p.provider} className="dc-prov">
                      <dt className="mono">{m.sync.providerLabel(p.provider)}</dt>
                      <dd>
                        <ul className="dc-list sm">
                          {p.artifacts.map((a) => <li key={`a-${a.store}`} className="mono">{m.purge.artifacts}: {m.purge.store(a.store, String(a.count))}</li>)}
                          {p.editions.length > 0 && <li className="mono">{m.purge.editions}: {p.editions.join(', ')}</li>}
                          {p.caches.map((c) => <li key={`c-${c.store}`} className="mono">{m.purge.caches}: {m.purge.store(c.store, String(c.count))}</li>)}
                          {p.backup_retention_days !== undefined && <li>{m.purge.backups(p.backup_retention_days)}</li>}
                          {p.error !== undefined && <li><Banner tone="danger" title={m.purge.providerError(p.error)} /></li>}
                        </ul>
                      </dd>
                    </div>
                  ))}
                </dl>
                <p className="sm mono">{m.purge.host(plan.host.files, plan.host.answers, plan.host.scrubbed_answers)}</p>
                {plan.manual.length > 0 && <ManualNotice names={plan.manual} />}
              </div>
            )}
            {plan !== undefined && !plan.ready && <Banner tone="warning" title={m.purge.notReady} />}
          </DialogBody>
          <DialogFooter>
            <Button onClick={onClose}>{m.purge.cancel}</Button>
            <Button variant="primary" onClick={() => { setStep(2); }} {...(notReady ? { disabledReason: dry.isFetching ? m.purge.checking : m.purge.notReady } : {})}>{m.purge.cont}</Button>
          </DialogFooter>
        </>
      ) : (
        <>
          <DialogBody>
            <p>{m.purge.consequence}</p>
            {purge.isError && <Failure error={purge.error} fallback={m.purge.fallback} />}
            {!still && <p className="sm muted">{m.purge.holdHint}</p>}
            <Field label={<>{m.purge.typeLabel}: <span className="mono">{id}</span></>} hint={m.purge.typeHint}>
              {(f) => <Input {...f} autoComplete="off" value={typed} onChange={(e) => { setTyped(e.target.value); }} />}
            </Field>
          </DialogBody>
          <DialogFooter>
            <Button onClick={() => { setStep(1); setTyped(''); purge.reset(); }}>{m.purge.back}</Button>
            {still
              ? <Button variant="danger-solid" loading={purge.isPending} onClick={fire} {...(blocked === undefined ? {} : { disabledReason: blocked })}>{m.purge.confirm}</Button>
              : <HoldToConfirm onConfirm={fire} label={m.purge.hold} disabledReason={blocked} />}
          </DialogFooter>
        </>
      )}
    </Dialog>
  );
}
