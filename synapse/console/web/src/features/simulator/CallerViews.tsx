import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { SimLine as Line } from './lines';
import { useCan } from '@/auth';
import { Banner, Button, ExternalLink, Field, Icon, Input, NumberPad, Panel, Pill, Select, Stepper, Thread, Timer, formatClock, formatVersion, useToast, UntrustedText, type ThreadMessage } from '@/ui';
import { CallerCard } from './CallerCard';
import type { Channel } from './callerTransport';
import { messages } from './messages';
import type { Problem, useCaller } from './useCaller';

export type Caller = ReturnType<typeof useCaller>;

/** Each state has one h2. Focus moves to it when the state changes. */
export const StateHeading = ({ children }: { readonly children: ReactNode }) => (
  <h2 tabIndex={-1}>{children}</h2>
);

/** The Live wall needs calls.watch (supervisor): an admin or superuser who places test calls gets no link it cannot open. */
function WallLink({ children }: { readonly children: ReactNode }) {
  const can = useCan();
  if (!can('calls.watch')) return null;
  return <ExternalLink href="/wall" className="caller-wall"><Icon name="activity" /><span>{children} {messages.newTab}</span><Icon name="arrow-up-right" size="sm" /></ExternalLink>;
}

const personName = (name?: string) => (name ? <UntrustedText text={name} /> : undefined);
const labels = (m: typeof messages.chat) => ({ ai: 'AI', you: 'You', person: 'Person', newLines: m.newLines, typing: m.typing, sendAgain: m.sendAgain });

/** `canWall`: the viewer may open the Live wall (calls.watch); otherwise the last step has no wall sentence. */
export function Ready({ lines, callers, onStart, canWall = false }: { readonly lines: readonly Line[]; readonly callers: readonly string[] | undefined; readonly onStart: (channel: Channel, line: Line, customer: string) => void; readonly canWall?: boolean }) {
  const [channel, setChannel] = useState<Channel>('call');
  const [lineId, setLineId] = useState(lines[0]?.id);
  const [customer, setCustomer] = useState('');
  const who = callers?.includes(customer) ? customer : callers?.[0] ?? '';
  const line = lines.find((l) => l.id === lineId) ?? lines[0];
  const m = messages.ready;
  const answered = (l: Line) => `${l.flow} ${formatVersion(l.version)}`;
  return (
    <div className="caller-cols">
      <Panel title={m.heading} headingLevel={2}>
        <div className="col g4">
          <fieldset className="caller-opts caller-choose">
            <legend>{m.chooser}</legend>
            {(['call', 'chat'] as const).map((c) => (
              <label key={c} className="opt">
                <input type="radio" name="mode" value={c} checked={channel === c} onChange={() => { setChannel(c); }} />
                <Icon name={c === 'call' ? 'phone' : 'message'} />
                <span><b>{m[c].title}</b><br /><span className="sm">{m[c].hint}</span></span>
              </label>
            ))}
          </fieldset>
          {lines.length > 1 ? (
            <fieldset className="caller-opts">
              <legend>{m.line}</legend>
              {lines.map((l) => (
                <label key={l.id} className="opt">
                  <input type="radio" name="line" checked={l.id === line?.id} onChange={() => { setLineId(l.id); }} />
                  <span>
                    <b><UntrustedText text={l.label} /></b> {l.testOnly && <Pill tone="warning">{messages.testOnly}</Pill>}
                    <br /><span className="sm">{m.answeredBy} <UntrustedText text={answered(l)} />{l.studio && <> {m.studioLine(l.number)}</>}</span>
                  </span>
                </label>
              ))}
            </fieldset>
          ) : line && (
            <dl className="caller-kv">
              <dt>{m.lineFact}</dt>
              <dd><b><UntrustedText text={line.label} /></b> {line.testOnly && <Pill tone="warning">{messages.testOnly}</Pill>} <span className="sm">{m.answeredBy} <UntrustedText text={answered(line)} />{line.studio && <> {m.studioLine(line.number)}</>}</span></dd>
            </dl>
          )}
          {callers && (callers.length === 0 ? (
            <p className="sm"><Icon name="info" /> <span>{messages.card.unavailable}</span></p>
          ) : (
            <div className="caller-pretend">
              <Field label={m.pretend} hint={m.pretendHint}>
                {(control) => (
                  <Select {...control} value={who} options={callers.map((c) => ({ value: c, label: c }))} onValueChange={setCustomer} />
                )}
              </Field>
            </div>
          ))}
          <div className="row g3 wrap">
            <Button variant="primary" icon={channel === 'call' ? 'phone' : 'message'} onClick={() => { if (line) onStart(channel, line, who); }}>
              {channel === 'call' ? m.callButton : m.chatButton}
            </Button>
            <span className="sm">{channel === 'call' ? m.callNote : m.chatNote}</span>
          </div>
        </div>
      </Panel>
      <Panel title={m.next} headingLevel={3}>
        <div className="col g3">
          <ol className="caller-steps numbered">
            {(channel === 'call' ? m.callSteps : m.chatSteps).map((s, i) => (
              <li key={s[0]}><b>{s[0]}</b>{s[1]}{i === 2 && canWall && <> {messages.watchOn} <WallLink>{messages.wall}</WallLink></>}</li>
            ))}
          </ol>
          <p className="sm">{channel === 'call' ? m.speakers : m.noPins}</p>
        </div>
      </Panel>
    </div>
  );
}

export function Connecting({ c }: { readonly c: Caller }) {
  const m = messages.connecting;
  const t = c.target;
  const call = t?.channel === 'call';
  return (
    <div className="caller-cols">
      <Panel title={call ? m.callHeading(<UntrustedText text={t.lineName} srLabel={messages.lineSr} />) : m.chatHeading(<UntrustedText text={t?.lineName ?? ''} srLabel={messages.lineSr} />)} headingLevel={2} actions={<Pill tone="live" icon={call ? 'phone' : 'message'}>{m.pill}</Pill>}>
        <div className="col g3">
          <p>{m.usually} {call ? m.asCall(<UntrustedText text={t.customer} />) : m.asChat(<UntrustedText text={t?.customer ?? ''} />)}</p>
          <Stepper label={messages.progress} steps={call ? m.callSteps : m.chatSteps} current={c.step} words={messages.stepWords} />
          <div className="row g3 wrap">
            <Button icon="x" onClick={c.cancel}>{call ? m.cancelCall : m.cancelChat}</Button>
            <span className="sm">{call ? m.cancelCallHint : m.cancelChatHint}</span>
          </div>
        </div>
      </Panel>
      <Panel title={call ? m.micTitle : m.keptTitle}>
        <p>{call ? m.micBody : m.keptBody}</p>
      </Panel>
    </div>
  );
}

function VerifyForm({ who, onVerify, onIdentity }: { readonly who: string; readonly onVerify: Caller['verify']; readonly onIdentity: Caller['identity'] }) {
  const m = messages.verify;
  // Uncontrolled: a controlled input mirrors its value into the DOM `value` attribute, which would put the PIN in the markup.
  const pinRef = useRef<HTMLInputElement>(null);
  const last4Ref = useRef<HTMLInputElement>(null);
  const clear = () => { if (pinRef.current) pinRef.current.value = ''; if (last4Ref.current) last4Ref.current.value = ''; };
  const [status, setStatus] = useState<'idle' | 'busy' | 'ok' | 'failed' | 'unavailable'>('idle');
  // undefined while loading (show nothing, so "unavailable" does not flash); null when the demo cannot say.
  const [last4, setLast4] = useState<string | null | undefined>(undefined);
  useEffect(() => { let live = true; void onIdentity().then((i) => { if (live) setLast4(i?.card_last4 ?? null); }); return () => { live = false; }; }, [onIdentity]);
  const digits = (v: string, max: number) => v.replace(/\D/g, '').slice(0, max);
  const submit = async () => {
    const pin = pinRef.current?.value ?? '';
    const last4 = last4Ref.current?.value ?? '';
    if (status === 'busy' || pin.length < 4 || last4.length !== 4) return;
    setStatus('busy');
    clear();
    // The transport adds the customer id itself; the page never sees it.
    try { const r = await onVerify({ pin, card_last4: last4 }); setStatus(r === 'unavailable' ? 'unavailable' : r ? 'ok' : 'failed'); } catch { setStatus('failed'); }
  };
  return (
    <details className="verify" onToggle={(e) => { if (!e.currentTarget.open) clear(); }}>
      <summary><Icon name="shield-check" /> {m.summary}</summary>
      <form className="col g3" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        {last4 !== undefined && <CallerCard name={last4 === null ? undefined : who} last4={last4 ?? undefined} />}
        <p className="sm">{m.checkingAs(<UntrustedText text={who} />)} {m.callWhere}</p>
        <Field label={m.pin}>
          {(control) => <Input {...control} ref={pinRef} type="password" inputMode="numeric" autoComplete="one-time-code" maxLength={6} onInput={(e) => { e.currentTarget.value = digits(e.currentTarget.value, 6); }} />}
        </Field>
        <NumberPad deleteLabel={m.deleteDigit} onDigit={(d) => { if (pinRef.current) pinRef.current.value = (pinRef.current.value + d).slice(0, 6); }} onDelete={() => { if (pinRef.current) pinRef.current.value = pinRef.current.value.slice(0, -1); }} />
        <Field label={m.last4}>
          {(control) => <Input {...control} ref={last4Ref} placeholder={m.last4Placeholder} inputMode="numeric" autoComplete="off" maxLength={4} onInput={(e) => { e.currentTarget.value = digits(e.currentTarget.value, 4); }} />}
        </Field>
        <div className="row g3 wrap">
          <Button type="submit" loading={status === 'busy'}>{m.submit}</Button>
          <span className="sm" role="status">{status === 'idle' ? m.notSent : status === 'busy' ? m.checking : status === 'ok' ? m.ok : status === 'unavailable' ? m.unavailable : m.failed}</span>
        </div>
        <p className="sm">{m.neverShown}</p>
      </form>
    </details>
  );
}

/** Chat verification: date of birth first, then the one-time code the bank sends. Neither goes into the chat. */
function ChatVerifyForm({ who, onVerify }: { readonly who: string; readonly onVerify: Caller['verify'] }) {
  const m = messages.verify;
  const dobRef = useRef<HTMLInputElement>(null);
  const codeRef = useRef<HTMLInputElement>(null);
  const [step, setStep] = useState<'dob' | 'code'>('dob');
  const [status, setStatus] = useState<'idle' | 'busy' | 'ok' | 'failed' | 'unavailable'>('idle');
  const submit = async () => {
    if (status === 'busy') return;
    const dob = dobRef.current?.value ?? '';
    const code = codeRef.current?.value ?? '';
    if (step === 'dob' ? !/^\d{4}-\d{2}-\d{2}$/.test(dob) : code.length !== 6) return;
    setStatus('busy');
    if (codeRef.current) codeRef.current.value = '';
    try {
      const r = await onVerify(step === 'dob' ? { dob } : { code });
      if (r === 'codeSent') { setStep('code'); setStatus('idle'); } else setStatus(r === 'unavailable' ? 'unavailable' : r ? 'ok' : 'failed');
    } catch { setStatus('failed'); }
  };
  return (
    <details className="verify" open>
      <summary><Icon name="shield-check" /> {m.summary}</summary>
      <form className="col g3" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <p className="sm">{m.checkingAs(<UntrustedText text={who} />)} {m.chatWhere}</p>
        {step === 'dob' ? (
          <Field key="dob" label={m.dob}>{(control) => <Input {...control} ref={dobRef} type="date" autoComplete="off" />}</Field>
        ) : (
          <Field key="code" label={m.code}>
            {(control) => <Input {...control} ref={codeRef} type="password" inputMode="numeric" autoComplete="one-time-code" maxLength={6} onInput={(e) => { e.currentTarget.value = e.currentTarget.value.replace(/\D/g, '').slice(0, 6); }} />}
          </Field>
        )}
        <div className="row g3 wrap">
          <Button type="submit" loading={status === 'busy'}>{step === 'dob' ? m.sendCode : m.checkCode}</Button>
          {step === 'code' && <Button onClick={() => { setStep('dob'); setStatus('idle'); }}>{m.resendCode}</Button>}
          <span className="sm" role="status">{status === 'idle' ? (step === 'dob' ? m.notSent : m.codeSent) : status === 'busy' ? m.checking : status === 'ok' ? m.ok : status === 'unavailable' ? m.unavailable : m.failed}</span>
        </div>
        <p className="sm">{m.neverShownChat}</p>
      </form>
    </details>
  );
}

function Strip({ c, chat }: { readonly c: Caller; readonly chat: boolean }) {
  const t = c.target;
  const who = t?.customer ?? '';
  return (
    <div className="caller-strip">
      <div className="row g3 wrap">
        <Pill tone="ai"><UntrustedText text={t?.lineName ?? ''} /></Pill>
        {c.verified ? <Pill tone="verified">Verified</Pill> : <Pill tone="unverified">Not verified</Pill>}
        {c.switched && <Pill tone="live" icon="message">{messages.call.startedAsChat}</Pill>}
        <span>{(chat ? messages.chat.chatting : messages.call.calling)(<UntrustedText text={who} />)}</span>
        {c.ref !== undefined && (chat || c.switched) && <span className="mono">{messages.problem.ref(c.ref)}</span>}
      </div>
      <div className="caller-timer"><Timer since={c.since} /><small>{chat ? messages.chat.length : messages.call.length}</small></div>
    </div>
  );
}

function PersonBanner({ c }: { readonly c: Caller }) {
  if (!c.person || c.person.left) return null;
  return (
    <div className="alert tone-human" role="status">
      <Icon name="headset" />
      <div className="grow">
        <b>{messages.person.joined(personName(c.person.name))}</b>. {messages.person.tookOverBy(personName(c.person.name), formatClock(c.person.at))}
      </div>
    </div>
  );
}

function ChatThread({ c, title }: { readonly c: Caller; readonly title: string }) {
  return <Thread label={title} messages={c.thread} typing={c.typing} labels={labels(messages.chat)} onRetry={c.retry} />;
}

function Composer({ onSend }: { readonly onSend: (text: string) => void }) {
  const m = messages.chat;
  const [text, setText] = useState('');
  const box = useRef<HTMLTextAreaElement>(null);
  const submit = () => {
    const value = text.trim();
    if (!value) return;
    onSend(value);
    setText('');
    box.current?.focus();
  };
  return (
    <form className="col" onSubmit={(e) => { e.preventDefault(); submit(); }}>
      <label htmlFor="caller-msg">{m.composer}</label>
      <textarea
        id="caller-msg"
        ref={box}
        className="in"
        rows={2}
        maxLength={500}
        placeholder={m.placeholder}
        value={text}
        onChange={(e) => { setText(e.target.value.slice(0, 500)); }}
        onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); } }}
      />
      <div className="row g3 wrap">
        <span className="sm grow">{m.hint} <span>{m.count(text.length)}</span></span>
        <Button type="submit" variant="primary" icon="arrow-right">{m.send}</Button>
      </div>
    </form>
  );
}

export function Live({ c }: { readonly c: Caller }) {
  const t = c.target;
  const line = <UntrustedText text={t?.lineName ?? ''} srLabel={messages.lineSr} />;
  const who = t?.customer ?? '';
  const chat = c.channel === 'chat';
  const switching = c.phase === 'switching';
  const m = messages.call;
  const ch = messages.chat;
  return (
    <div className="col g4">
      {switching ? <StateHeading>{ch.switchingHeading(line)}</StateHeading> : <StateHeading>{chat ? ch.heading(line) : c.switched ? m.onChatHeading(line) : m.heading(line)}</StateHeading>}
      <Strip c={c} chat={chat} />
      {chat && <PersonBanner c={c} />}
      <div className="caller-cols">
        {(chat || c.switched) && (
          <Panel title={chat ? ch.thread : m.thread} headingLevel={3} actions={chat ? (c.person && !c.person.left ? <Pill tone="human">{messages.person.pill}</Pill> : <Pill tone="ai">{ch.withAi}</Pill>) : <Pill tone="ai">{m.withAi}</Pill>}>
            <div className={chat ? 'col g3 caller-chat' : 'col g3'}>
              <ChatThread c={c} title={ch.thread} />
              {chat && !switching && <Composer onSend={c.send} />}
            </div>
          </Panel>
        )}
        <div className={chat ? 'col g4' : 'col g4 caller-side'}>
          {switching ? (
            <Panel title={ch.switchingTitle} actions={<Pill tone="live" icon="phone">{messages.connecting.pill}</Pill>}>
              <div className="col g3">
                <p>{ch.switchingNote}</p>
                <Stepper label={messages.progress} steps={ch.switchSteps} current={1} words={messages.stepWords} />
                <div className="row g3 wrap"><Button icon="x" onClick={c.stay}>{ch.stay}</Button><span className="sm">{ch.stayHint}</span></div>
              </div>
            </Panel>
          ) : (
            <Panel title={m.controls}>
              <div className="col g3">
                {chat ? (
                  <>
                    {/* Switch to a call (and its Try again) adds a voice leg to this chat: the same test call, already confirmed in the real-call dialog, so it does not ask again. */}
                    {c.switchError && (
                      <Banner tone="danger" title={ch.stillInChat} action={<Button onClick={() => { void c.switchToCall(); }}>{ch.tryAgain}</Button>}>{ch.switchFailed}</Banner>
                    )}
                    <div className="col"><Button icon="phone" onClick={() => { void c.switchToCall(); }}>{ch.switchButton}</Button><span className="sm">{ch.switchHint}</span></div>
                    <div className="col"><Button variant="danger-solid" icon="x" onClick={() => { void c.hangup(); }}>{ch.endButton}</Button><span className="sm">{ch.endHint}</span></div>
                  </>
                ) : (
                  <>
                    <div className="col">
                      <Button icon={c.muted ? 'mic-off' : 'mic'} aria-keyshortcuts="Alt+M" loading={c.mutePending} onClick={() => { void c.setMute(!c.muted); }}>{c.muted ? m.unmute : m.mute}</Button>
                      <span className="sm"><kbd>Alt</kbd>+<kbd>M</kbd> {m.shortcut}</span>
                      <p className={c.muteError ? 'sm err' : 'sm'} role="status" aria-label={m.muteStatus}>{c.muteError ? m.muteFailed : c.muted ? m.micOff : m.micOn}</p>
                    </div>
                    <div className="col"><Button variant="danger-solid" icon="phone-off" onClick={() => { void c.hangup(); }}>{m.hangUp}</Button><span className="sm">{c.switched ? m.hangUpKept : m.hangUpHint}</span></div>
                  </>
                )}
                {chat && !c.switched ? <ChatVerifyForm who={who} onVerify={c.verify} /> : <VerifyForm who={who} onVerify={c.verify} onIdentity={c.identity} />}
                <WallLink>{chat ? ch.watch : m.watch}</WallLink>
              </div>
            </Panel>
          )}
        </div>
      </div>
    </div>
  );
}

export function Ended({ c }: { readonly c: Caller }) {
  const m = messages.ended;
  const chat = c.target?.channel === 'chat';
  const toast = useToast();
  const copy = () => {
    void navigator.clipboard.writeText(c.ref ?? '').then(() => { toast.push({ tone: 'success', title: m.copied }); }, () => { toast.push({ tone: 'danger', title: messages.card.copyFailed }); });
  };
  const t = c.target;
  return (
    <div className="caller-cols">
      <Panel title={chat ? m.chatHeading : m.callHeading} headingLevel={2} actions={<Pill tone="unverified" icon={chat ? 'message' : 'phone-off'}>{messages.ended.line}: <UntrustedText text={t?.lineName ?? ''} /></Pill>}>
        <div className="col g3">
          <p>{m.reason[chat ? 'chat' : 'call'][c.endReason]}</p>
          {c.person && <p className="row"><Icon name="headset" /> {messages.person.helped(personName(c.person.name))}</p>}
          <dl className="caller-kv">
            <dt>{chat ? messages.chat.length : messages.call.length}</dt><dd><Timer seconds={c.elapsed} /></dd>
            <dt>{m.line}</dt><dd><UntrustedText text={t?.lineName ?? ''} /></dd>
            <dt>{m.support}</dt>
            <dd><span className="mono">{messages.problem.ref(c.ref ?? '')}</span> <Button size="sm" icon="copy" onClick={copy}>{chat ? m.copyChat : m.copyCall}</Button> <span className="sm">{chat ? m.copyChatHint : m.copyCallHint}</span></dd>
          </dl>
          <div className="row g3 wrap">
            <Button variant="primary" icon={chat ? 'message' : 'phone'} onClick={() => { if (t) void c.start(t); }}>{chat ? m.newChat : m.callAgain}</Button>
            <Button variant="quiet" onClick={c.reset}>{m.change}</Button>
            <WallLink>{chat ? m.seeChat : m.seeCall}</WallLink>
          </div>
        </div>
      </Panel>
      {chat && (
        <Panel title={m.said}>
          <p className="sm">{m.keptUntil}</p>
          <ChatThread c={c} title={m.said} />
        </Panel>
      )}
    </div>
  );
}

export function ProblemView({ c, problem }: { readonly c: Caller; readonly problem: Problem }) {
  const m = messages.problem;
  const chat = c.target?.channel === 'chat';
  const text = problem.limit === 'rate' ? m.cause.rate : problem.kind === 'service' ? (chat ? m.cause.serviceChat : m.cause.serviceCall) : m.cause[problem.kind];
  const t = c.target;
  return (
    <div className="caller-cols">
      <Panel title={chat ? m.chatHeading : m.callHeading} headingLevel={2}>
        <div className="col g3">
          <p className="row"><Icon name={problem.kind === 'mic' ? 'mic-off' : problem.kind === 'signedout' ? 'alert' : 'x'} /> {text}</p>
          {problem.kind === 'mic' && (
            <div><b>{m.fixTitle}</b><ol className="caller-steps">{m.fix.map((s) => <li key={s}>{s}</li>)}</ol></div>
          )}
          <div className="row g3 wrap">
            {problem.kind === 'signedout' ? (
              <Button variant="primary" onClick={() => { window.location.reload(); }}>{m.signIn}</Button>
            ) : problem.kind === 'session' ? (
              <Button variant="primary" icon="message" onClick={() => { if (t) void c.start(t); }}>{messages.ended.newChat}</Button>
            ) : (
              <Button variant="primary" icon="repeat" onClick={() => { if (t) void c.start(t); }}>{m.tryAgain}</Button>
            )}
            {problem.ref !== undefined && <span className="sm"><span className="mono">{m.ref(problem.ref)}</span> {m.refHint}</span>}
          </div>
        </div>
      </Panel>
      {problem.kind === 'session' && (
        <Panel title={messages.ended.said}><ChatThread c={c} title={messages.ended.said} /></Panel>
      )}
    </div>
  );
}

export type { ThreadMessage };
