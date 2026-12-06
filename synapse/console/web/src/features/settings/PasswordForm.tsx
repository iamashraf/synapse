import { useQueryClient } from '@tanstack/react-query';
import { useRef, useState, type SyntheticEvent } from 'react';
import { apiQuery, endpoints, isApiError, request, setCsrfToken } from '@/api';
import { Banner, Button, Field, Input, PasswordRules, useToast } from '@/ui';
import { messages } from './messages';
import { changePasswordEndpoint } from './queries';
import { checkPassword, isReason, reasons, type Reason } from './rules';

type Failure =
  | { readonly kind: 'weak'; readonly reasons: readonly Reason[] }
  | { readonly kind: 'tooMany' | 'network' | 'server'; readonly ref?: string };

interface PasswordFormProps {
  readonly username: string;
  /** Called after the server accepted the change and the session was refreshed. */
  readonly onChanged?: () => void;
  /** Set on the must-change page: shows Sign out beside the button. */
  readonly onSignOut?: () => void;
}

/**
 * Change your own password. The three passwords live only in this component's state and go through
 * `request` directly, so no query cache keeps them. A wrong current password is a field error, never a lost session.
 */
export function PasswordForm({ username, onChanged, onSignOut }: PasswordFormProps) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [current, setCurrent] = useState('');
  const [password, setPassword] = useState('');
  const [repeat, setRepeat] = useState('');
  const [shown, setShown] = useState(false);
  const [touched, setTouched] = useState(false);
  const [wrongCurrent, setWrongCurrent] = useState(false);
  const [differs, setDiffers] = useState(false);
  const [failure, setFailure] = useState<Failure | undefined>();
  const [busy, setBusy] = useState(false);
  const posting = useRef(false);
  const curRef = useRef<HTMLInputElement>(null);
  const passRef = useRef<HTMLInputElement>(null);
  const repRef = useRef<HTMLInputElement>(null);
  const must = onSignOut !== undefined;

  const submit = async (event: SyntheticEvent) => {
    event.preventDefault();
    if (posting.current) return;
    setTouched(true);
    if (current === '') return curRef.current?.focus();
    if (password === '') return passRef.current?.focus();
    if (password !== repeat) {
      setDiffers(true);
      return repRef.current?.focus();
    }
    posting.current = true;
    setBusy(true);
    setFailure(undefined);
    setWrongCurrent(false);
    try {
      await request(changePasswordEndpoint, { body: { current, new: password } });
      setCurrent('');
      setPassword('');
      setRepeat('');
      setShown(false);
      setTouched(false);
      // The server ended the old session and set a new cookie and CSRF token: read /api/me again so the next write carries the new one.
      try {
        setCsrfToken((await queryClient.query({ ...apiQuery(endpoints.me), staleTime: 0 })).csrf);
      } catch {
        // The change itself succeeded. If the refetch failed the session gate shows the sign-in form or a retry.
      }
      toast.push({ tone: 'success', ...messages.changed });
      onChanged?.();
    } catch (error) {
      if (isApiError(error) && error.code === 'invalid_credentials') {
        setWrongCurrent(true);
        curRef.current?.focus();
      } else if (isApiError(error) && error.code === 'weak_password') {
        const listed = error.details?.['reasons'];
        setFailure({ kind: 'weak', reasons: Array.isArray(listed) ? listed.filter(isReason) : [] });
        passRef.current?.focus();
      } else if (isApiError(error) && error.status === 429) setFailure({ kind: 'tooMany' });
      else if (isApiError(error) && (error.kind === 'network' || error.kind === 'timeout')) {
        setFailure({ kind: 'network', ...(error.ref !== undefined && { ref: error.ref }) });
      } else setFailure({ kind: 'server', ...(isApiError(error) && error.ref !== undefined && { ref: error.ref }) });
    } finally {
      posting.current = false;
      setBusy(false);
    }
  };

  const text = failure && failure.kind !== 'weak' ? messages[failure.kind] : undefined;
  const type = shown ? 'text' : 'password';
  return (
    <form className="set-form" onSubmit={(event) => void submit(event)} noValidate>
      {failure?.kind === 'weak' && (
        <Banner tone="danger" title={messages.weak.title}>
          {messages.weak.body}
          <ul className="set-reasons">
            {failure.reasons.map((reason) => <li key={reason}>{messages.rules[reason]}</li>)}
          </ul>
        </Banner>
      )}
      {failure && text && (
        <Banner tone="danger" title={text.title}>
          {text.body}
          {failure.kind !== 'weak' && failure.ref !== undefined && ` ${messages.ref} ${failure.ref}`}
        </Banner>
      )}
      <Field label={messages.current} {...(must && !wrongCurrent && { hint: messages.currentHint })}
        {...(wrongCurrent ? { error: messages.wrongCurrent } : touched && current === '' ? { error: messages.currentRequired } : {})}>
        {(control) => (
          <Input {...control} ref={curRef} type={type} value={current} autoComplete="current-password" spellCheck={false}
            onChange={(event) => { setCurrent(event.target.value); setWrongCurrent(false); }} />
        )}
      </Field>
      <Field label={messages.password} {...(touched && password === '' && { error: messages.passwordRequired })}>
        {(control) => (
          <Input {...control} ref={passRef} type={type} value={password} autoComplete="new-password" spellCheck={false}
            onChange={(event) => { setPassword(event.target.value); setDiffers(false); setFailure((f) => (f?.kind === 'weak' ? undefined : f)); }} />
        )}
      </Field>
      <Field label={messages.repeat} {...(differs && { error: messages.mismatch })}>
        {(control) => (
          <Input {...control} ref={repRef} type={type} value={repeat} autoComplete="new-password" spellCheck={false}
            onChange={(event) => { setRepeat(event.target.value); setDiffers(false); }} />
        )}
      </Field>
      <div>
        <Button variant="quiet" icon={shown ? 'eye-off' : 'eye'} aria-pressed={shown} onClick={() => { setShown(!shown); }}>
          {messages.show}
        </Button>
      </div>
      <PasswordRules className="set-rules" reasons={reasons} met={checkPassword(username, password, current)} failed={failure?.kind === 'weak' ? failure.reasons : []} messages={messages} />
      <div className={must ? 'set-foot between' : 'set-foot'}>
        {must && <Button onClick={onSignOut}>{messages.signOut}</Button>}
        <Button type="submit" variant="primary" loading={busy}>{must ? messages.mustSubmit : messages.save}</Button>
      </div>
    </form>
  );
}
