import { useEffect, useRef, useState, type SyntheticEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useRecentUsernames } from '@/auth';
import { apiQuery, endpoints, isApiError, request } from '@/api';
import { Banner, Button, Field, Input, LazyAutocomplete } from '@/ui';
import { messages } from './messages';
import { loginTestIds } from './testIds';

type Failure = 'invalid' | 'server' | 'sessionLost' | 'tooMany' | 'network' | 'secondFactor';

interface LoginScreenProps {
  /** Resolves false when the session did not start (the follow-up /api/me still answered 401). */
  readonly onSignedIn: () => unknown;
  /** The user was signed out under a running screen: say so above the form. */
  readonly sessionEnded?: boolean;
}

/**
 * The sign-in form. The password lives only in this component's state and is cleared after every
 * attempt. It goes through `request` directly, not a mutation or query, so no cache keeps it.
 */
export default function LoginScreen({ onSignedIn, sessionEnded = false }: LoginScreenProps) {
  // A failed health call shows nothing extra: it must never block sign-in.
  const health = useQuery({ ...apiQuery(endpoints.health), retry: false });
  const { names, remember, forget } = useRecentUsernames();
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
      else {
        remember(username);
        if ((await onSignedIn()) === false) setFailure({ kind: 'sessionLost' });
      }
    } catch (error) {
      setPassword('');
      if (isApiError(error) && error.status === 429) setFailure({ kind: 'tooMany' });
      else if (isApiError(error) && (error.kind === 'network' || error.kind === 'timeout')) {
        setFailure({ kind: 'network', ...(error.ref !== undefined && { ref: error.ref }) });
      } else if (isApiError(error) && ((error.status ?? 0) >= 500 || error.code === 'host_not_allowed')) setFailure({ kind: 'server', ...(error.ref !== undefined && { ref: error.ref }) });
      else setFailure({ kind: 'invalid' });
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
          {health.data?.devBanner === true && (
            <div data-testid={loginTestIds.devBanner}>
              <Banner tone="warning" title={messages.devBanner.title}>{messages.devBanner.body(window.location.origin)}</Banner>
            </div>
          )}
          {sessionEnded && <Banner tone="warning" title={messages.sessionEnded} />}
          {failure && text && (
            <div data-testid={failure.kind === 'sessionLost' ? loginTestIds.sessionLost : loginTestIds.error}>
              <Banner tone={failure.kind === 'secondFactor' ? 'warning' : 'danger'} title={text.title}>
                {text.body}
                {failure.ref !== undefined && ` ${messages.ref} ${failure.ref}`}
              </Banner>
            </div>
          )}
          <Field label={messages.username} hint={messages.usernameHint} {...(usernameError && { error: usernameError })}>
            {(control) => {
              const common = { ...control, ref: first, 'data-testid': loginTestIds.username, autoComplete: 'username', onBlur: () => { setTouched((previous) => ({ ...previous, username: true })); } };
              // Remembered names make the field a combobox with suggestions; without any it stays a plain input.
              return names.length === 0 ? <Input {...common} value={username} onChange={(event) => { setUsername(event.target.value); }} /> : (
                <LazyAutocomplete
                  {...common}
                  value={username}
                  onValueChange={setUsername}
                  listLabel={messages.recentUsernames}
                  items={names.filter((n) => n.toLowerCase().startsWith(username.trim().toLowerCase()) && n !== username).map((n) => ({ id: n, label: n }))}
                />
              );
            }}
          </Field>
          {names.length > 0 && <Button type="button" variant="quiet" onClick={forget}>{messages.clearRecent}</Button>}
          <Field label={messages.password} {...(passwordError && { error: passwordError })}>
            {(control) => (
              <Input
                {...control}
                ref={second}
                data-testid={loginTestIds.password}
                type="password"
                value={password}
                autoComplete="current-password"
                onChange={(event) => { setPassword(event.target.value); }}
                onBlur={() => { setTouched((previous) => ({ ...previous, password: true })); }}
              />
            )}
          </Field>
          <Button type="submit" variant="primary" loading={busy} data-testid={loginTestIds.submit}>
            {messages.submit}
          </Button>
        </form>
      </main>
    </>
  );
}
