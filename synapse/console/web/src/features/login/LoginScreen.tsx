import { useEffect, useRef, useState, type SyntheticEvent } from 'react';
import { endpoints, isApiError, request } from '@/api';
import { Banner, Button, Field, Input } from '@/ui';
import { messages } from './messages';

type Failure = 'invalid' | 'tooMany' | 'network' | 'secondFactor';

interface LoginScreenProps {
  readonly onSignedIn: () => void;
}

/**
 * The sign-in form. The password lives only in this component's state and is cleared after every
 * attempt. It goes through `request` directly, not a mutation or query, so no cache keeps it.
 */
export default function LoginScreen({ onSignedIn }: LoginScreenProps) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [touched, setTouched] = useState({ username: false, password: false });
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<{ readonly kind: Failure; readonly ref?: string } | undefined>();
  const posting = useRef(false);
  const first = useRef<HTMLInputElement>(null);
  const second = useRef<HTMLInputElement>(null);

  useEffect(() => {
    first.current?.focus();
  }, []);

  const usernameError = touched.username && username.trim() === '' ? messages.usernameRequired : undefined;
  const passwordError = touched.password && password === '' ? messages.passwordRequired : undefined;

  const submit = async (event: SyntheticEvent) => {
    event.preventDefault();
    if (posting.current) return;
    if (username.trim() === '' || password === '') {
      setTouched({ username: true, password: true });
      (username.trim() === '' ? first : second).current?.focus();
      return;
    }
    posting.current = true;
    setBusy(true);
    setFailure(undefined);
    try {
      const result = await request(endpoints.login, { body: { username: username.trim(), password } });
      setPassword('');
      if (result.kind === 'second_factor') setFailure({ kind: 'secondFactor' });
      else onSignedIn();
    } catch (error) {
      setPassword('');
      if (isApiError(error) && error.status === 429) setFailure({ kind: 'tooMany' });
      else if (isApiError(error) && (error.kind === 'network' || error.kind === 'timeout')) {
        setFailure({ kind: 'network', ...(error.ref !== undefined && { ref: error.ref }) });
      } else setFailure({ kind: 'invalid' });
    } finally {
      posting.current = false;
      setBusy(false);
    }
  };

  const text = failure && messages[failure.kind];
  return (
    <>
      <a className="skip" href="#main">
        {messages.skip}
      </a>
      <main id="main" tabIndex={-1}>
        <form className="col g3" onSubmit={(event) => void submit(event)} noValidate>
          <h1>{messages.title}</h1>
          {failure && text && (
            <Banner tone={failure.kind === 'secondFactor' ? 'warning' : 'danger'} title={text.title}>
              {text.body}
              {failure.ref !== undefined && ` ${messages.ref} ${failure.ref}`}
            </Banner>
          )}
          <Field label={messages.username} hint={messages.usernameHint} {...(usernameError && { error: usernameError })}>
            {(control) => (
              <Input
                {...control}
                ref={first}
                value={username}
                autoComplete="username"
                onChange={(event) => { setUsername(event.target.value); }}
                onBlur={() => { setTouched((previous) => ({ ...previous, username: true })); }}
              />
            )}
          </Field>
          <Field label={messages.password} {...(passwordError && { error: passwordError })}>
            {(control) => (
              <Input
                {...control}
                ref={second}
                type="password"
                value={password}
                autoComplete="current-password"
                onChange={(event) => { setPassword(event.target.value); }}
                onBlur={() => { setTouched((previous) => ({ ...previous, password: true })); }}
              />
            )}
          </Field>
          <Button type="submit" variant="primary" loading={busy}>
            {messages.submit}
          </Button>
        </form>
      </main>
    </>
  );
}
