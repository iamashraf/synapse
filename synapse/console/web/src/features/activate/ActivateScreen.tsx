import { useEffect, useRef, useState, type SyntheticEvent } from 'react';
import { isApiError, request } from '@/api';
import { rememberUsername } from '@/auth';
import { Banner, Button, Field, Icon, Input, PasswordRules, useRouter } from '@/ui';
import { formatInviteCode } from './inviteCode';
import { messages } from './messages';
import { activateEndpoint } from './queries';
import { checkPassword, isReason, reasons, type Reason } from './rules';
import { installActivateFixtures } from './fixtureApi';
import './ActivateScreen.css';

// Fixture mode only. Spelled out so a normal build drops the fake rules.
if (import.meta.env.VITE_FIXTURES === '1') installActivateFixtures();

type Failure =
  | { readonly kind: 'weak'; readonly reasons: readonly Reason[] }
  | { readonly kind: 'tooMany' | 'network' | 'server'; readonly ref?: string };

/**
 * The public activation page: no session needed. The invite code and passwords live only in this
 * component's state. The call goes through `request` directly, so no query cache keeps them.
 */
export default function ActivateScreen() {
  const { navigate } = useRouter();
  const [username, setUsername] = useState('');
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [repeat, setRepeat] = useState('');
  const [shown, setShown] = useState(false);
  const [touched, setTouched] = useState({ username: false, code: false, password: false });
  const [badCode, setBadCode] = useState(false);
  const [differs, setDiffers] = useState(false);
  const [failure, setFailure] = useState<Failure | undefined>();
  const [busy, setBusy] = useState(false);
  const [doneAs, setDoneAs] = useState<string | undefined>();
  const posting = useRef(false);
  const userRef = useRef<HTMLInputElement>(null);
  const codeRef = useRef<HTMLInputElement>(null);
  const passRef = useRef<HTMLInputElement>(null);
  const repeatRef = useRef<HTMLInputElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    userRef.current?.focus();
  }, []);
  useEffect(() => {
    if (doneAs !== undefined) heading.current?.focus();
  }, [doneAs]);

  const submit = async (event: SyntheticEvent) => {
    event.preventDefault();
    if (posting.current) return;
    const name = username.trim();
    setTouched({ username: true, code: true, password: true });
    if (name === '') return userRef.current?.focus();
    if (code === '') return codeRef.current?.focus();
    if (password === '') return passRef.current?.focus();
    if (password !== repeat) {
      setDiffers(true);
      return repeatRef.current?.focus();
    }
    posting.current = true;
    setBusy(true);
    setFailure(undefined);
    setBadCode(false);
    try {
      await request(activateEndpoint, { body: { username: name, inviteCode: code, newPassword: password } });
      setPassword('');
      setRepeat('');
      setCode('');
      setShown(false);
      rememberUsername(name);
      setDoneAs(name);
    } catch (error) {
      if (isApiError(error) && error.code === 'invalid_invite') {
        setBadCode(true);
        codeRef.current?.focus();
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

  const brand = (
    <div className="act-brand">
      <Icon name="sliders" />
      <span>Synapse</span>
    </div>
  );

  if (doneAs !== undefined) {
    return (
      <main id="main" className="act-page">
        <div className="panel act-card">
          {brand}
          <span className="act-done-icon"><Icon name="check" /></span>
          <h1 ref={heading} tabIndex={-1}>{messages.doneTitle}</h1>
          <p className="act-lead">{messages.doneBody(doneAs)}</p>
          <div className="act-foot">
            <Button variant="primary" onClick={() => { navigate('/'); }}>{messages.goToSignIn}</Button>
          </div>
        </div>
      </main>
    );
  }

  const text = failure && failure.kind !== 'weak' ? messages[failure.kind] : undefined;
  const type = shown ? 'text' : 'password';
  return (
    <>
      <a className="skip" href="#main">{messages.skip}</a>
      <main id="main" className="act-page">
        <form className="panel act-card" onSubmit={(event) => void submit(event)} noValidate>
          {brand}
          <h1>{messages.title}</h1>
          <p className="act-lead">{messages.lead}</p>
          {failure?.kind === 'weak' && (
            <Banner tone="danger" title={messages.weak.title}>
              {messages.weak.body}
              <ul className="act-reasons">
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
          <Field label={messages.username} hint={messages.usernameHint} {...(touched.username && username.trim() === '' && { error: messages.usernameRequired })}>
            {(control) => (
              <Input {...control} ref={userRef} value={username} autoComplete="username" spellCheck={false} autoCapitalize="none"
                onChange={(event) => { setUsername(event.target.value); }} />
            )}
          </Field>
          <div className="act-code">
          <Field label={messages.code} hint={messages.codeHint}
            {...(badCode ? { error: messages.invalidInvite } : touched.code && code === '' ? { error: messages.codeRequired } : {})}>
            {(control) => (
              <Input {...control} ref={codeRef} value={code} autoComplete="off" spellCheck={false} autoCapitalize="characters"
                onChange={(event) => { setCode(formatInviteCode(event.target.value)); setBadCode(false); }} />
            )}
          </Field>
          </div>
          <Field label={messages.password} {...(touched.password && password === '' && { error: messages.passwordRequired })}>
            {(control) => (
              <Input {...control} ref={passRef} type={type} value={password} autoComplete="new-password" spellCheck={false}
                onChange={(event) => { setPassword(event.target.value); setDiffers(false); setFailure((f) => (f?.kind === 'weak' ? undefined : f)); }} />
            )}
          </Field>
          <Field label={messages.repeat} {...(differs && { error: messages.mismatch })}>
            {(control) => (
              <Input {...control} ref={repeatRef} type={type} value={repeat} autoComplete="new-password" spellCheck={false}
                onChange={(event) => { setRepeat(event.target.value); setDiffers(false); }} />
            )}
          </Field>
          <div>
            <Button variant="quiet" icon={shown ? 'eye-off' : 'eye'} aria-pressed={shown} onClick={() => { setShown(!shown); }}>
              {messages.show}
            </Button>
          </div>
          <PasswordRules className="act-rules" reasons={reasons} met={checkPassword(username, password)} failed={failure?.kind === 'weak' ? failure.reasons : []} messages={messages} />
          <div className="act-foot">
            <Button type="submit" variant="primary" loading={busy}>{messages.submit}</Button>
          </div>
        </form>
      </main>
    </>
  );
}
