import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { isApiError, request } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { Banner, Button, ConfirmDialog, ErrorState, Field, ForbiddenNotice, IdText, Input, PageHeader, Panel, SkeletonRows, StatTile, UntrustedText } from '@/ui';
import { erasePost, useSummary, type ErasureResult } from './queries';
import './PrivacyScreen.css';

const ID = /^C[0-9]{4}$/;

/** Superuser only: erase one customer's memory, voiceprint and consent. Irreversible. The id is typed twice (form, then dialog), sent once and never shown again. */
export default function PrivacyScreen() {
  const me = useMe();
  const client = useQueryClient();
  const counts = useSummary();
  const [id, setId] = useState('');
  const [again, setAgain] = useState('');
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState<ErasureResult>();
  const erase = useMutation({
    mutationFn: () => request(erasePost, { body: { customer_id: id.trim(), confirm: true, confirm_customer_id: again.trim() } }),
    onSuccess: async (r) => { setResult(r); setId(''); setAgain(''); setOpen(false); await client.invalidateQueries({ queryKey: ['erasureSummary'] }); },
  });
  const err = erase.error;
  const forbidden = (isApiError(err) && err.forbidden) || (isApiError(counts.error) && counts.error.forbidden);
  const close = () => { setOpen(false); setAgain(''); erase.reset(); };
  if (forbidden) return <ForbiddenNotice what="the privacy page" needed={rolesFor('erasure.run')} yours={roleName(me.roles)} />;
  const c = counts.data;

  return (
    <div className="col g4">
      <PageHeader title="Privacy">Erase everything held about one customer: memory, voiceprint and voice consent.</PageHeader>
      <Panel title="Preview: voice consent today" headingLevel={2}>
        {counts.isError ? <ErrorState title="The counts are not available" onRetry={() => { void counts.refetch(); }}>Erasing stays off until they load.</ErrorState>
          : !c ? <SkeletonRows label="Loading the counts" /> : (
            <div className="privacy-counts">
              <StatTile value={c.enrolled} label="Enrolled" />
              <StatTile value={c.opted_out} label="Opted out" />
              <StatTile value={c.erased} label="Erased" />
            </div>
          )}
      </Panel>
      <Panel title="Erase a customer" headingLevel={2}>
        <Banner tone="warning" title="This cannot be undone.">The customer's memory, voiceprint and consent are deleted for good. The action is recorded in the audit log without the customer ID.</Banner>
        <form className="privacy-form" onSubmit={(e) => { e.preventDefault(); setOpen(true); }}>
          <Field label="Customer ID" hint="For example C1234">{(f) => <Input {...f} value={id} maxLength={5} autoComplete="off" onChange={(e) => { setId(e.target.value); }} />}</Field>
          <div><Button type="submit" variant="danger" {...(!c ? { disabledReason: 'The counts are loading. Review them first.' } : ID.test(id.trim()) ? {} : { disabledReason: 'Enter a customer ID such as C1234' })}>Erase customer</Button></div>
        </form>
        {result && (
          <div aria-live="polite">
            {result.done
              ? <Banner tone="verified" title="Erased.">{`Customer ${result.customer} is erased.`}</Banner>
              : <Banner tone="warning" title="Only partly erased.">{`Customer ${result.customer}: still to do: ${result.remaining.join(', ')}. Run the erase again to finish.`}</Banner>}
          </div>
        )}
      </Panel>
      <ConfirmDialog
        open={open}
        tone="danger"
        title="Erase this customer?"
        consequence="Memory, voiceprint and consent are deleted. This cannot be undone."
        confirmLabel="Erase for good"
        busy={erase.isPending}
        {...(again.trim() === id.trim() ? {} : { disabledReason: 'Type the same customer ID again to enable this.' })}
        problem={err && (
          <Banner tone="danger" title="The customer was not confirmed erased.">
            {isApiError(err) ? <UntrustedText text={err.message} srLabel="Server message: " /> : 'The request failed.'}{isApiError(err) && err.ref !== undefined && <> Reference <IdText value={err.ref} label="reference" copy /></>}
          </Banner>
        )}
        onConfirm={() => { erase.mutate(); }}
        onCancel={close}
      >
        <Field label="Type the customer ID again" hint="It must match the ID you entered.">{(f) => <Input {...f} value={again} maxLength={5} autoComplete="off" onChange={(e) => { setAgain(e.target.value); }} />}</Field>
      </ConfirmDialog>
    </div>
  );
}
