import { useEffect, useRef, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { endpoints, isApiError, request, type WrapupBody } from '@/api';
import { Banner, Button, Field, Panel, Select } from '@/ui';
import { messages as m } from './messages';
import { usePendingReplies } from './queries';
import { deskTestIds } from './testIds';

type Disposition = WrapupBody['disposition'];
const order = ['resolved', 'callback_needed', 'no_answer'] as const;

interface WrapUpProps {
  /** The call was moved to another queue: the outcome is fixed, so the picker is replaced by a line. */
  readonly transferred?: { readonly name: string };
  /** The server's presence state after the save: ready, or what a save after the wrap-up ran out left as it was. */
  readonly onSaved: (state: string) => void;
  readonly onBack: () => void;
}

/** The server refuses (409) until the call has ended: that is shown as "not yet", never as a failure. */
export function WrapUp({ onSaved, onBack, transferred }: WrapUpProps) {
  const [value, setValue] = useState<Disposition>('resolved');
  const saveRef = useRef<HTMLButtonElement>(null);
  useEffect(() => { saveRef.current?.focus(); }, []); // the call view is gone: keep focus on the page, at the way forward
  const save = useMutation({
    mutationFn: (disposition: Disposition) => request(endpoints.agentWrapup, { body: { disposition } }),
    onSuccess: (ack) => { onSaved(ack.state); },
  });
  const lost = usePendingReplies().at(-1);
  const notYet = save.isError && isApiError(save.error) && save.error.status === 409;
  const problem = notYet ? m.wrapup.notYet : m.wrapup.failed;
  return (
    <Panel title={m.wrapup.title}>
      <form className="col g3" onSubmit={(e) => { e.preventDefault(); if (!save.isPending) save.mutate(transferred ? 'transferred' : value); }}>
        <p className="sm">{transferred ? m.wrapup.transferredLead : m.wrapup.lead}</p>
        {lost && <Banner tone="warning" role="alert" title={m.wrapup.replyLost}><q>{lost.text}</q></Banner>}
        {save.isError && <Banner tone={notYet ? 'warning' : 'danger'} role="alert" title={problem.title}>{problem.body}</Banner>}
        {transferred ? <p data-testid={deskTestIds.wrapupTransferred}><b>{m.wrapup.transferredTo(transferred.name)}</b></p> : (
          <Field label={m.wrapup.disposition}>
            {(control) => (
              <Select {...control} value={value} onChange={(e) => { setValue(e.target.value as Disposition); }}>
                {order.map((d) => <option key={d} value={d}>{m.wrapup.options[d]}</option>)}
              </Select>
            )}
          </Field>
        )}
        <div className="row g2">
          <Button ref={saveRef} type="submit" variant="primary" loading={save.isPending}>{save.isPending ? m.wrapup.saving : m.wrapup.save}</Button>
          {!transferred && <Button onClick={onBack}>{m.wrapup.back}</Button>}
        </div>
      </form>
    </Panel>
  );
}
