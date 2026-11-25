import { useEffect, useRef, useState } from 'react';
import { isApiError } from '@/api';
import { Banner, Button, ConfirmDialog, Field, IdText, Input, PageHeader, Panel, Pill, Skeleton, UntrustedText } from '@/ui';
import { messages as t } from './messages';
import { useCheckLocks, useUnlock, type LockKind } from './queries';
import './CustomerLocksScreen.css';

const ID = /^C[0-9]{4}$/;
interface Checked { readonly tail: string; readonly pin: boolean; readonly dob: boolean }
interface Done { readonly kind: LockKind; readonly tail: string; readonly lifted: boolean }

/** A failed request as a banner: the server's own fixed text, a short title, never the typed id. */
function Problem({ error, which }: { readonly error: unknown; readonly which: 'check' | 'unlock' }) {
  const api = isApiError(error) ? error : undefined;
  const ref = api?.ref !== undefined && <> {t.refShort} <IdText value={api.ref} label="reference" copy /></>;
  if (api?.code === 'outcome_unknown') return <Banner tone="warning" title={t.unknownOutcome.title}><span>{t.unknownOutcome.body}</span>{ref}</Banner>;
  const text = api?.serverMessage ?? t.failed.body;
  if (api?.status === 429) return <Banner tone="warning" title={t.rate[which]}><UntrustedText text={text} srLabel="Server message: " />{ref}</Banner>;
  return <Banner tone="danger" title={t.failed[which]}><UntrustedText text={text} srLabel="Server message: " />{ref}</Banner>;
}

/** Supervisor only: read a customer's two locks and lift one. The id is typed here, sent in a body, and lives only in this component's state. */
export default function CustomerLocksScreen() {
  const [id, setId] = useState('');
  const [again, setAgain] = useState('');
  const [checked, setChecked] = useState<Checked>();
  const [asking, setAsking] = useState<LockKind>();
  const [done, setDone] = useState<Done>();
  const [unknown, setUnknown] = useState<unknown>();
  const field = useRef<HTMLInputElement>(null);
  const sent = useRef(false); // in flight before `busy` renders: blocks a same-tick Escape, Cancel or Enter (ConfirmDialog guards its own button)
  const check = useCheckLocks(() => id.trim());
  const unlock = useUnlock(() => id.trim(), () => again.trim(), () => asking ?? 'pin');
  const valid = ID.test(id.trim());
  useEffect(() => { field.current?.focus(); }, []);

  const edit = (value: string) => { setId(value); setChecked(undefined); setDone(undefined); setUnknown(undefined); check.reset(); };
  const close = () => { setAsking(undefined); setAgain(''); unlock.reset(); sent.current = false; };
  // Escape and Cancel do nothing while the request runs: closing then would hide the outcome.
  const cancel = () => { if (!sent.current) close(); };
  const confirm = () => {
    if (sent.current || asking === undefined || checked === undefined) return;
    sent.current = true;
    const kind = asking;
    unlock.mutate(undefined, {
      onSuccess: (r) => {
        setDone({ kind, tail: r.customer, lifted: r.unlocked });
        if (r.unlocked) { setId(''); setChecked(undefined); } else setChecked({ ...checked, [kind]: false }); // a lifted lock ends the task: the id goes, the next step is a fresh Check
        close();
      },
      onError: (e) => { if (isApiError(e) && e.code === 'outcome_unknown') { setUnknown(e); setChecked(undefined); close(); } },
      onSettled: () => { sent.current = false; },
    });
  };

  return (
    <div className="locks-page">
      <PageHeader title={t.title}>{t.lead}</PageHeader>
      <Panel title={t.checkTitle} headingLevel={2}>
        <div className="locks-card">
        <form className="locks-form" onSubmit={(e) => { e.preventDefault(); setDone(undefined); setUnknown(undefined); check.mutate(undefined, { onSuccess: (r) => { setChecked({ tail: r.customer, pin: r.pin_locked, dob: r.dob_locked }); } }); }}>
          <Field label={t.idLabel} hint={t.idHint}>{(f) => <Input {...f} ref={field} value={id} maxLength={5} autoComplete="off" spellCheck={false} onChange={(e) => { edit(e.target.value); }} />}</Field>
          <div><Button type="submit" variant="primary" loading={check.isPending} {...(valid ? {} : { disabledReason: t.checkReason })}>{t.check}</Button></div>
        </form>
        {check.isError && <Problem error={check.error} which="check" />}
        </div>
      </Panel>
      {unknown !== undefined && <Problem error={unknown} which="unlock" />}
      {check.isPending && <Panel title={t.checking} headingLevel={2}><Skeleton /></Panel>}
      {checked && (
        <Panel title={<>{t.resultTitle} <span className="mono">{checked.tail}</span></>} headingLevel={2}>
          <ul className="locks-rows">
            {(['pin', 'dob'] as const).map((kind) => {
              const on = checked[kind];
              return (
                <li key={kind}>
                  <span className="what"><b>{t.kinds[kind]}</b>{on ? <Pill tone="warning" icon="lock">{t.locked}</Pill> : <Pill tone="unverified">{t.notLocked}</Pill>}</span>
                  <span className="act"><Button size="sm" onClick={() => { setAsking(kind); }} {...(on ? {} : { disabledReason: t.unlockOff })}>{t.unlock}</Button></span>
                </li>
              );
            })}
          </ul>
          <p className="sm muted">{t.sameShape}</p>
        </Panel>
      )}
      {done && (done.lifted
        ? <Banner tone="verified" title={t.done.title}>{t.done.body(done.kind, done.tail)}</Banner>
        : <Banner tone="unverified" title={t.wasNotLocked.title}>{t.wasNotLocked.body}</Banner>)}
      <p className="sm muted">{t.footer}</p>
      <ConfirmDialog
        open={asking !== undefined && checked !== undefined}
        title={asking !== undefined && checked !== undefined ? t.dialog.title(asking, checked.tail) : t.title}
        consequence={t.dialog.consequence}
        confirmLabel={t.dialog.confirm}
        busy={unlock.isPending}
        {...(again.trim() === id.trim() ? {} : { disabledReason: t.dialog.mismatch })}
        problem={unlock.isPending ? <Banner tone="unverified" title={t.working} /> : unlock.isError && <Problem error={unlock.error} which="unlock" />}
        onConfirm={confirm}
        onCancel={cancel}
      >
        <Field label={t.dialog.again} hint={t.dialog.againHint}>{(f) => <Input {...f} value={again} maxLength={5} autoComplete="off" spellCheck={false} onKeyDown={(e) => { if (e.key === 'Enter' && again.trim() === id.trim() && !unlock.isPending) confirm(); }} onChange={(e) => { setAgain(e.target.value); }} />}</Field>
      </ConfirmDialog>
    </div>
  );
}
