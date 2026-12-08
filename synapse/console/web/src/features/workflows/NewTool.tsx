import { useMutation } from '@tanstack/react-query';
import { useState } from 'react';
import { request, saveDraft, studioForm } from '@/api';
import { Can, useGuard } from '@/auth';
import { Button, Dialog, DialogBody, DialogFooter, Field, Input, href, useRouter } from '@/ui';
import { messages } from './messages';

const m = messages.newTool;
const NAME = /^[a-z][a-z_]{0,31}$/;

/** A new HTTP tool: pick its id, and the studio's own template becomes the first draft. */
export function NewTool({ taken }: { readonly taken: readonly string[] }) {
  const [open, setOpen] = useState(false);
  return (
    <Can action="studio.build">
      <Button icon="plus" onClick={() => { setOpen(true); }}>{m.create}</Button>
      <Dialog open={open} title={m.create} onClose={() => { setOpen(false); }}>
        <Body taken={taken} onCancel={() => { setOpen(false); }} />
      </Dialog>
    </Can>
  );
}

function Body({ taken, onCancel }: { readonly taken: readonly string[]; readonly onCancel: () => void }) {
  const [name, setName] = useState('');
  const [problem, setProblem] = useState<string>();
  const guard = useGuard();
  const { navigate } = useRouter();
  const create = useMutation({
    mutationFn: () => guard(async () => {
      const params = { kind: 'tool', name };
      const { template } = await request(studioForm, { params });
      // a built-in's id gets no http template
      if (template['backend'] !== 'http') { setProblem(m.nameTaken); return; }
      await request(saveDraft, { params, body: { body: template }, headers: { 'If-None-Match': '*' } });
      navigate(href('/workflows/:kind/:name', params));
    }),
  });
  return (
    <>
      <DialogBody>
        <form id="wf-new-tool" noValidate onSubmit={(e) => {
          e.preventDefault();
          const wrong = !NAME.test(name) ? m.nameBad : taken.includes(name) ? m.nameTaken : undefined;
          setProblem(wrong);
          if (wrong === undefined) create.mutate();
        }}>
          <Field label={m.nameLabel} hint={m.nameHint} {...(problem === undefined ? {} : { error: problem })}>
            {(c) => <Input {...c} value={name} maxLength={32} autoComplete="off" autoFocus onChange={(e) => { setName(e.target.value); setProblem(undefined); }} />}
          </Field>
        </form>
        {create.isError && <p className="err" role="alert">{m.failed}</p>}
      </DialogBody>
      <DialogFooter>
        <Button onClick={onCancel}>{m.cancel}</Button>
        <Button type="submit" form="wf-new-tool" variant="primary" loading={create.isPending}>{m.confirm}</Button>
      </DialogFooter>
    </>
  );
}
