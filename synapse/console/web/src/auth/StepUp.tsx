import { createContext, useCallback, useContext, useRef, useState, type ReactNode } from 'react';
import { useMutation } from '@tanstack/react-query';
import { field, isApiError, num, object, request, type Endpoint } from '@/api';
import { Button, Dialog, DialogBody, DialogFooter, Field, Input } from '@/ui';

const m = {
  title: 'Confirm it is you',
  titleFor: (what: string) => `Confirm it is you to ${what}`,
  body: 'This step changes what is live. Enter your password again. It confirms this one step only.',
  password: 'Password',
  submit: 'Confirm',
  busy: 'Checking',
  wrong: 'That password is not right.',
  throttled: 'Too many tries. Wait a few minutes, then try again.',
  failed: 'Could not check the password. Try again.',
  empty: 'Enter your password',
} as const;

/** The console's one password re-check (synapse/console/stepup.py); shared by every screen with a guarded step. */
const stepUpEndpoint: Endpoint<'/api/studio/stepup', { readonly password: string; readonly challenge: string }, { readonly expiresInSeconds: number }> = {
  key: 'studioStepUp', method: 'POST', path: '/api/studio/stepup', parse: object({ expiresInSeconds: field('expires_in_seconds', num) }),
};

export class StepUpCancelled extends Error {
  constructor() {
    super('step-up cancelled');
    this.name = 'StepUpCancelled';
  }
}

/** `what` names the step in the password dialog's title: "go live with v2". */
type Guard = <T>(action: () => Promise<T>, what?: string) => Promise<T>;
const GuardContext = createContext<Guard | null>(null);

/**
 * Runs an action; when the server answers step_up_required, asks for the password for that exact request (its
 * `challenge`) and runs it once more. The grant pays for that one request only (synapse/console/stepup.py).
 * A second step_up_required is the action's error: there is no second dialog.
 */
export function useGuard(): Guard {
  const guard = useContext(GuardContext);
  if (guard === null) throw new Error('useGuard needs a StepUpProvider');
  return guard;
}

interface Pending { readonly challenge: string; readonly what: string | undefined; readonly resolve: () => void; readonly reject: (error: unknown) => void }

const challengeOf = (error: unknown) => {
  const c = isApiError(error) && error.code === 'step_up_required' ? error.details?.['challenge'] : undefined;
  return typeof c === 'string' ? c : undefined;
};

export function StepUpProvider({ children }: { readonly children: ReactNode }) {
  const [pending, setPending] = useState<Pending | null>(null);
  // One dialog at a time: a second challenge waits for the first answer, so no waiter is left unsettled.
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  const guard = useCallback<Guard>(async (action, what) => {
    try {
      return await action();
    } catch (error) {
      const challenge = challengeOf(error);
      if (challenge === undefined) throw error;
      const turn = queue.current.then(() => new Promise<void>((resolve, reject) => { setPending({ challenge, what, resolve, reject }); }));
      queue.current = turn.catch(() => undefined);
      await turn;
      return action();
    }
  }, []);
  return (
    <GuardContext value={guard}>
      {children}
      <StepUpDialog
        open={pending !== null}
        challenge={pending?.challenge ?? ''}
        what={pending?.what}
        onDone={() => { pending?.resolve(); setPending(null); }}
        onCancel={() => { pending?.reject(new StepUpCancelled()); setPending(null); }}
      />
    </GuardContext>
  );
}

function StepUpDialog({ open, challenge, what, onDone, onCancel }: {
  readonly open: boolean; readonly challenge: string; readonly what: string | undefined; readonly onDone: () => void; readonly onCancel: () => void;
}) {
  return (
    <Dialog open={open} onClose={onCancel} title={what === undefined ? m.title : m.titleFor(what)}>
      <StepUpForm key={challenge} challenge={challenge} onDone={onDone} onCancel={onCancel} />
    </Dialog>
  );
}

/** Mounts with the dialog, so the password never outlives it. */
function StepUpForm({ challenge, onDone, onCancel }: { readonly challenge: string; readonly onDone: () => void; readonly onCancel: () => void }) {
  const [password, setPassword] = useState('');
  const check = useMutation({ mutationFn: () => request(stepUpEndpoint, { body: { password, challenge } }), onSuccess: onDone });
  const status = isApiError(check.error) ? check.error.status : undefined;
  const error = !check.isError ? undefined : status === 401 ? m.wrong : status === 429 ? m.throttled : m.failed;
  return (
    <form onSubmit={(event) => { event.preventDefault(); if (password !== '') check.mutate(); }}>
      <DialogBody>
        <p>{m.body}</p>
        <Field label={m.password} {...(error === undefined ? (password === '' ? { hint: m.empty } : {}) : { error })}>
          {(control) => (
            <Input {...control} type="password" autoComplete="current-password" value={password} maxLength={256} autoFocus
              onChange={(event) => { setPassword(event.target.value); }} />
          )}
        </Field>
      </DialogBody>
      <DialogFooter>
        <Button onClick={onCancel}>Cancel</Button>
        <Button type="submit" variant="primary" loading={check.isPending} {...(password === '' ? { disabledReason: m.empty, reasonAs: 'tooltip' as const } : {})}>
          {check.isPending ? m.busy : m.submit}
        </Button>
      </DialogFooter>
    </form>
  );
}
