import { useId, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { isApiError, request, saveBindingDraft, type BindingBody, type StudioSummary } from '@/api';
import { Banner, ConfirmDialog, Field, Input, RadioGroup, Select, formatVersion, href, useRouter, useToast } from '@/ui';
import { messages } from './messages';

const m = messages.studioLines.dialog;
/** A studio block name (console studio_api NAME) that is also an entrypoints line id (synapse/flow/lines.py LINE_ID). */
const LINE_ID = /^[a-z][a-z_]{0,23}$/;
const E164 = /^\+[1-9][0-9]{6,14}$/;
type Exposure = BindingBody['exposure'];

interface Props {
  readonly open: boolean;
  /** Every studio object: the flows with a live version are the choices, a binding of the same name is updated. */
  readonly objects: readonly StudioSummary[];
  readonly onClose: () => void;
}

function problemOf(error: unknown): string {
  const status = isApiError(error) ? error.status : undefined;
  return status === 412 ? m.problem.stale : status === 403 ? m.problem.forbidden : status === 400 || status === 422 ? m.problem.invalid : m.problem.other;
}

/** Saves a studio binding draft for a live studio flow, then opens it in Workflows: the studio gate is the only way it goes live. */
export function StudioBindDialog({ open, objects, onClose }: Props) {
  const client = useQueryClient();
  const { navigate } = useRouter();
  const { push } = useToast();
  const flows = objects.filter((o) => o.kind === 'flow' && o.live !== null && !o.live.disabled);
  const [picked, setFlow] = useState('');
  // The list may load after the dialog opens, so the first flow is the default until one is picked.
  const flow = flows.some((f) => f.name === picked) ? picked : flows[0]?.name ?? '';
  const [line, setLine] = useState('');
  const [label, setLabel] = useState('');
  const [number, setNumber] = useState('');
  const [exposure, setExposure] = useState<Exposure>('test_only');
  const exposureLabel = useId();
  const version = flows.find((f) => f.name === flow)?.live?.version ?? '';
  const id = line.trim();
  const typed = number.trim();
  const existing = objects.find((o) => o.kind === 'binding' && o.name === id);
  const lineBad = id !== '' && !LINE_ID.test(id);
  const labelBad = label.trim().length > 60;
  const numberBad = typed !== '' && !E164.test(typed);
  const save = useMutation({
    mutationFn: () => request(saveBindingDraft, {
      params: { name: id },
      headers: existing?.draftRev == null ? { 'If-None-Match': '*' } : { 'If-Match': `"${String(existing.draftRev)}"` },
      body: { body: { line: id, label: label.trim(), number: typed === '' ? null : typed, flow, version, exposure } },
    }),
    onSuccess: async () => {
      // every studio read refetches (Workflows keys all start with "studio")
      await client.invalidateQueries({ predicate: (q) => String(q.queryKey[0]).startsWith('studio') && q.queryKey[0] !== 'studioImpact' });
      push({ tone: 'success', ...m.done(id) });
      onClose();
      navigate(href('/workflows/:kind/:name', { kind: 'binding', name: id }));
    },
  });
  const disabledReason = flows.length === 0 ? m.noFlows : id === '' || lineBad ? m.lineBad : label.trim() === '' || labelBad ? m.labelBad : numberBad ? m.numberBad : undefined;
  return (
    <ConfirmDialog
      open={open}
      title={m.title}
      consequence={flow === '' ? m.noFlows : m.consequence(id === '' ? m.thisLine : id, flow, formatVersion(version), existing !== undefined)}
      confirmLabel={m.confirm}
      busy={save.isPending}
      problem={save.isError && <Banner tone="danger" title={m.problem.title}>{problemOf(save.error)}</Banner>}
      {...(disabledReason === undefined ? {} : { disabledReason })}
      onConfirm={() => { save.mutate(); }}
      onCancel={onClose}
    >
      <Field label={m.flow} hint={m.flowHint}>
        {(control) => <Select {...control} value={flow} options={flows.map((f) => ({ value: f.name, label: m.flowOption(f.name, formatVersion(f.live?.version ?? '')) }))} onValueChange={setFlow} />}
      </Field>
      <Field label={m.line} {...(lineBad ? { error: m.lineBad } : { hint: m.lineHint })}>
        {(control) => <Input {...control} value={line} autoComplete="off" spellCheck={false} onChange={(e) => { setLine(e.target.value); save.reset(); }} />}
      </Field>
      <Field label={m.label} {...(labelBad ? { error: m.labelBad } : {})}>
        {(control) => <Input {...control} value={label} maxLength={60} autoComplete="off" onChange={(e) => { setLabel(e.target.value); }} />}
      </Field>
      <Field label={m.number} {...(numberBad ? { error: m.numberBad } : { hint: m.numberHint })}>
        {(control) => <Input {...control} value={number} autoComplete="off" onChange={(e) => { setNumber(e.target.value); }} />}
      </Field>
      <div className="col g1">
        <span className="sm" id={exposureLabel}>{m.takes}</span>
        <RadioGroup className="lines-takes" labelledBy={exposureLabel} value={exposure} options={[{ value: 'test_only', label: messages.takes.test }, { value: 'public', label: messages.takes.callers }]} onChange={setExposure} />
      </div>
    </ConfirmDialog>
  );
}
