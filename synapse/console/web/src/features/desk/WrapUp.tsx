import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { endpoints, isApiError, request, type WrapupBody } from '@/api';
import { Banner, Button, Field, Panel, Select } from '@/ui';
import { messages as m } from './messages';

type Disposition = WrapupBody['disposition'];
const order: readonly Disposition[] = ['resolved', 'callback_needed', 'transferred', 'no_answer'];

interface WrapUpProps {
  readonly onSaved: () => void;
  readonly onBack: () => void;
}

/** The server refuses (409) until the call has ended: that is shown as "not yet", never as a failure. */
export function WrapUp({ onSaved, onBack }: WrapUpProps) {
  const [value, setValue] = useState<Disposition>('resolved');
  const save = useMutation({
    mutationFn: (disposition: Disposition) => request(endpoints.agentWrapup, { body: { disposition } }),
    onSuccess: onSaved,
  });
  const notYet = save.isError && isApiError(save.error) && save.error.status === 409;
  const problem = notYet ? m.wrapup.notYet : m.wrapup.failed;
  return (
    <Panel title={m.wrapup.title}>
      <form className="col g3" onSubmit={(e) => { e.preventDefault(); if (!save.isPending) save.mutate(value); }}>
        <p className="sm">{m.wrapup.lead}</p>
        {save.isError && <Banner tone={notYet ? 'warning' : 'danger'} role="alert" title={problem.title}>{problem.body}</Banner>}
        <Field label={m.wrapup.disposition}>
          {(control) => (
            <Select {...control} value={value} onChange={(e) => { setValue(e.target.value as Disposition); }}>
              {order.map((d) => <option key={d} value={d}>{m.wrapup.options[d]}</option>)}
            </Select>
          )}
        </Field>
        <div className="row g2">
          <Button type="submit" variant="primary" loading={save.isPending}>{save.isPending ? m.wrapup.saving : m.wrapup.save}</Button>
          <Button onClick={onBack}>{m.wrapup.back}</Button>
        </div>
      </form>
    </Panel>
  );
}
