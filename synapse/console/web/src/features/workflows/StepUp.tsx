import { createContext, useCallback, useContext, useState, type ReactNode } from 'react';
import { useMutation } from '@tanstack/react-query';
import { isApiError, request } from '@/api';
import { Button, Dialog, DialogBody, DialogFooter, Field, Input } from '@/ui';
import { messages } from './messages';
import { studioEndpoints } from './queries';

const m = messages.stepUp;

/** The person closed the password dialog: the action stops, and no problem is shown. */
export class StepUpCancelled extends Error {
  constructor() {
    super('step-up cancelled');
    this.name = 'StepUpCancelled';
  }
}

type Guard = <T>(action: () => Promise<T>) => Promise<T>;
const GuardContext = createContext<Guard | null>(null);

/**
 * Runs an action; when the server answers step_up_required, asks for the password and runs it once more.
 * A second step_up_required is the action's error: there is no second dialog.
 */
export function useGuard(): Guard {
  const guard = useContext(GuardContext);
  if (guard === null) throw new Error('useGuard needs a StepUpProvider');
  return guard;
}

interface Pending { readonly resolve: () => void; readonly reject: (error: unknown) => void }

export function StepUpProvider({ children }: { readonly children: ReactNode }) {
  const [pending, setPending] = useState<Pending | null>(null);
  const guard = useCallback<Guard>(async (action) => {
    try {
      return await action();
    } catch (error) {
      if (!(isApiError(error) && error.code === 'step_up_required')) throw error;
      await new Promise<void>((resolve, reject) => { setPending({ resolve, reject }); });
      return action();
    }
  }, []);
  return (
    <GuardContext value={guard}>
      {children}
      <StepUpDialog
        open={pending !== null}
        onDone={() => { pending?.resolve(); setPending(null); }}
        onCancel={() => { pending?.reject(new StepUpCancelled()); setPending(null); }}
      />
    </GuardContext>
  );
}

function StepUpDialog({ open, onDone, onCancel }: { readonly open: boolean; readonly onDone: () => void; readonly onCancel: () => void }) {
  return (
    <Dialog open={open} onClose={onCancel} title={m.title}>
      <StepUpForm onDone={onDone} onCancel={onCancel} />
    </Dialog>
  );
}

/** Mounts with the dialog, so the password never outlives it. */
function StepUpForm({ onDone, onCancel }: { readonly onDone: () => void; readonly onCancel: () => void }) {
  const [password, setPassword] = useState('');
  const check = useMutation({ mutationFn: () => request(studioEndpoints.stepUp, { body: { password } }), onSuccess: onDone });
  const status = isApiError(check.error) ? check.error.status : undefined;
  const error = !check.isError ? undefined : status === 401 ? m.wrong : status === 429 ? m.throttled : m.failed;
  return (
    <form onSubmit={(event) => { event.preventDefault(); if (password !== '') check.mutate(); }}>
      <DialogBody>
        <p>{m.body}</p>
        <Field label={m.password} {...(error === undefined ? {} : { error })}>
          {(control) => (
            <Input {...control} type="password" autoComplete="current-password" value={password} maxLength={256} autoFocus
              onChange={(event) => { setPassword(event.target.value); }} />
          )}
        </Field>
      </DialogBody>
      <DialogFooter>
        <Button onClick={onCancel}>Cancel</Button>
        <Button type="submit" variant="primary" loading={check.isPending} {...(password === '' ? { disabledReason: m.empty } : {})}>
          {check.isPending ? m.busy : m.submit}
        </Button>
      </DialogFooter>
    </form>
  );
}
