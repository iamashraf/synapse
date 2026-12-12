import { useMutation } from '@tanstack/react-query';
import { useState } from 'react';
import { request, saveDraft, studioForm } from '@/api';
import { useGuard } from '@/auth';
import { Button, Dialog, DialogBody, DialogFooter, Field, Input, href, useRouter } from '@/ui';
import { messages } from './messages';
import { Problem } from './Problem';

const m = messages.newDraft;
const NAME = /^[a-z][a-z_]{0,31}$/;
export const DRAFT_KINDS = ['guardrail', 'policy', 'template'] as const;
export type DraftKind = (typeof DRAFT_KINDS)[number] | 'flow';

/** The smallest flow the validator accepts: say one fixed line, then end. The canvas takes it from there. */
const blankFlow = (name: string) => ({
  schema: 1, flow: name, description: '', start: 'hello',
  steps: { hello: { type: 'say', line: 'GREETING', timeout_s: 10, on: { ok: 'bye', timeout: 'bye' } }, bye: { type: 'end' } },
});

/** A new guardrail, policy, template or blank flow: pick its id and a first draft is saved, then its page opens.
 * The studio's own form template is the first body; the server refuses a policy that widens a rule. */
export function NewDraft({ kind, taken, open, onClose }: { readonly kind: DraftKind; readonly taken: readonly string[]; readonly open: boolean; readonly onClose: () => void }) {
  return (
    <Dialog open={open} title={m.create(messages.kindLabel(kind))} onClose={onClose}>
      <Body kind={kind} taken={taken} onCancel={onClose} />
    </Dialog>
  );
}

function Body({ kind, taken, onCancel }: { readonly kind: DraftKind; readonly taken: readonly string[]; readonly onCancel: () => void }) {
  const [name, setName] = useState('');
  const [problem, setProblem] = useState<string>();
  const guard = useGuard();
  const { navigate } = useRouter();
  const create = useMutation({
    mutationFn: () => guard(async () => {
      const params = { kind, name };
      const body = kind === 'flow' ? blankFlow(name) : (await request(studioForm, { params })).template;
      await request(saveDraft, { params, body: { body }, headers: { 'If-None-Match': '*' } });
      navigate(kind === 'flow' ? href('/builder/flows/:name', { name }) : href('/workflows/:kind/:name', params));
    }),
  });
  return (
    <>
      <DialogBody>
        <form id="wf-new-draft" noValidate onSubmit={(e) => {
          e.preventDefault();
          const wrong = !NAME.test(name) ? m.nameBad : taken.includes(name) ? m.nameTaken : undefined;
          setProblem(wrong);
          if (wrong === undefined) create.mutate();
        }}>
          <Field label={m.nameLabel} hint={m.nameHint} {...(problem === undefined ? {} : { error: problem })}>
            {(c) => <Input {...c} value={name} maxLength={32} autoComplete="off" autoFocus onChange={(e) => { setName(e.target.value); setProblem(undefined); }} />}
          </Field>
        </form>
        <Problem error={create.error} />
      </DialogBody>
      <DialogFooter>
        <Button onClick={onCancel}>{m.cancel}</Button>
        <Button type="submit" form="wf-new-draft" variant="primary" loading={create.isPending}>{m.confirm}</Button>
      </DialogFooter>
    </>
  );
}
