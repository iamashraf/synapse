import { useEffect, useRef, useState, type ReactNode, type RefObject, type SubmitEvent } from 'react';
import type { UseQueryResult } from '@tanstack/react-query';
import { isApiError, type ChatMessages } from '@/api';
import { Banner, Button, DroppedNote, EmptyState, ErrorState, Field, Panel, Pill, SkeletonRows, UntrustedText } from '@/ui';
import { messages as m } from '../messages';
import '../builder.css';
import { isDown, useSend } from '../queries';
import { VoiceControl } from '../voice/VoiceControl';

const MAX_CHARS = 2000;

/** The gateway folds the studio's refusals into bad_request (400, a secret in the message) and conflict (409, a turn pending or the chat ended). */
function sendError(error: unknown): string {
  if (isApiError(error) && error.status === 400) return m.secretError;
  if (isApiError(error) && error.status === 409) return m.busyError;
  return m.sendFailed;
}

const isTurnCap = (code: string | null | undefined): code is keyof typeof m.turnCap => code === 'turn_tool_calls' || code === 'wall_s';

export function jobOf(items: ChatMessages['items']): 'working' | 'done' | 'refused' | 'unavailable' | 'unconfigured' | 'failed' | null {
  const last = items[items.length - 1];
  if (last === undefined) return null;
  if (last.role === 'admin') return 'working';
  // the studio can end a turn with no words once a proposal is staged (a retry finds it staged), so a staged proposal after the last message ends the wait
  const lastAdminId = items.findLast((a) => a.role === 'admin')?.id ?? 0;
  const staged = items.some((i) => i.role === 'tool' && i.ok !== false && i.text === 'draft.propose' && i.id > lastAdminId);
  if (last.role === 'tool') return staged ? null : 'working';
  if (last.code === 'limit' || isTurnCap(last.code)) return 'refused';
  if (last.code === 'unavailable') return 'unavailable';
  if (last.code === 'no_key') return 'unconfigured';
  // failed only when the turn's last step was refused and it staged nothing: a later step that worked, or a staged proposal, means it recovered
  const lastStep = items.findLast((i) => i.role === 'tool');
  return !staged && lastStep?.ok === false && lastStep.id > lastAdminId ? 'failed' : 'done';
}

function Job({ items }: { readonly items: ChatMessages['items'] }) {
  const job = jobOf(items);
  if (job === null) return null;
  const last = items[items.length - 1];
  const text = { working: m.jobWorking, done: m.jobDone, refused: isTurnCap(last?.code) && last.value !== undefined ? m.turnCap[last.code](last.value) : m.jobRefused, unavailable: m.jobUnavailable, unconfigured: m.jobUnconfigured, failed: m.jobFailed }[job];
  return (
    <div role="status" aria-label={m.jobLabel} className="builder-job">
      <Pill tone={job === 'done' ? 'verified' : job === 'working' ? 'unverified' : 'danger'}>{m.job[job]}</Pill> <span className="sm">{text}</span>
      {last?.code != null && <> <code className="xs">{m.reasonCode(last.code)}</code></>}
    </div>
  );
}

export function ChatPanel({ sid, thread, promoteOrder = [], onDown, onVoice, hold = false, onWaiting, bare = false, voiceBlocked, escapeScope, children }: {
  readonly sid: string; readonly thread: UseQueryResult<ChatMessages>; readonly promoteOrder?: readonly { readonly kind: string; readonly name: string }[] | undefined; readonly onDown: (error: unknown) => void; readonly onVoice?: (on: boolean) => void;
  /** Keep spoken text back: the last turn's proposal is not saved yet, so the next turn would build on an old revision. */
  readonly hold?: boolean; readonly onWaiting?: (n: number) => void;
  /** No panel header (the workspace names the chat itself); the AI disclosure moves under the composer. */
  readonly bare?: boolean;
  readonly voiceBlocked?: string | undefined;
  /** Escape stops voice only when it comes from inside this element. */
  readonly escapeScope?: RefObject<HTMLElement | null>;
  readonly children?: ReactNode;
}) {
  const send = useSend(sid);
  const [text, setText] = useState('');
  const empty = text.trim() === '';
  const box = useRef<HTMLTextAreaElement>(null);
  const closed = thread.data?.items.some((i) => i.code === 'limit') ?? false;
  const spoken = useRef<string[]>([]);
  const [waiting, setWaiting] = useState(0);
  const working = thread.data !== undefined && jobOf(thread.data.items) === 'working';

  // Spoken text waits while a turn runs (the studio takes one turn at a time), then goes as one normal message.
  useEffect(() => {
    if (waiting === 0 || spoken.current.length === 0 || working || hold || closed || send.isPending || thread.data === undefined) return;
    let n = 1, len = spoken.current[0]?.length ?? 0;
    while (n < spoken.current.length && len + 1 + (spoken.current[n]?.length ?? 0) <= MAX_CHARS) len += 1 + (spoken.current[n++]?.length ?? 0);
    const batch = spoken.current.splice(0, n).join(' ').slice(0, MAX_CHARS);
    send.mutate(batch, {
      onError: (e) => { setText((t) => (t === '' ? batch : `${t} ${batch}`).slice(0, MAX_CHARS)); onDown(e); },
      onSettled: () => { setWaiting(spoken.current.length); },
    });
  }, [waiting, working, hold, closed, send, thread.data, onDown]);
  useEffect(() => { onWaiting?.(waiting); }, [waiting, onWaiting]);

  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    if (empty || closed) return;
    send.mutate(text, {
      onSuccess: () => { setText(''); box.current?.focus(); },
      onError: onDown,
    });
  };

  const body = (
    <>
      {thread.data ? (
        thread.data.items.length === 0 ? (
          <EmptyState title={m.emptyThreadTitle}>{m.emptyThreadBody}</EmptyState>
        ) : (
          <div role="log" aria-live="polite" aria-label={m.logLabel} tabIndex={0} className="builder-log">
            <ol className="builder-turns">
              {thread.data.items.filter((i) => i.role !== 'tool' || i.ok === false).map((item) => (
                <li key={item.id} data-who={item.role} className="builder-turn">
                  <b>{item.role === 'admin' ? m.you : m.assistant}</b>
                  <UntrustedText text={item.role === 'tool' ? m.toolRefused(item.text) : item.text} />
                  {item.role === 'tool' && item.code != null && <code className="xs">{item.code}</code>}
                  {item.attachments !== undefined && item.attachments.length > 0 && (
                    <span className="xs muted"><UntrustedText text={m.attached(item.attachments)} /></span>
                  )}
                </li>
              ))}
            </ol>
          </div>
        )
      ) : thread.isError ? (
        isDown(thread.error) ? (
          <Banner tone="warning" title={m.down}>{m.downNext}</Banner>
        ) : (
          <ErrorState title={m.threadFailed} reference={isApiError(thread.error) ? thread.error.ref : undefined} onRetry={() => { void thread.refetch(); }}>
            {m.threadFailedNext}
          </ErrorState>
        )
      ) : (
        <SkeletonRows label={m.loadingThread} />
      )}
      {thread.data !== undefined && <DroppedNote count={thread.data.dropped} />}
      {thread.data !== undefined && <Job items={thread.data.items} />}
      {children}
      {promoteOrder.length >= 2 && (
        <footer className="sm">
          <b>{m.promoteOrder}</b>
          <ol className="builder-promote">{promoteOrder.map((d) => <li key={`${d.kind} ${d.name}`}>{m.kindWord[d.kind] ?? d.kind} <UntrustedText text={d.name} /></li>)}</ol>
        </footer>
      )}
      <form onSubmit={submit} className="builder-composer">
        <VoiceControl
          key={closed ? 'closed' : 'open'}
          disabledReason={closed ? m.closedReason : voiceBlocked}
          escapeScope={escapeScope}
          short={bare}
          waiting={waiting}
          onText={(t) => { spoken.current.push(t); setWaiting(spoken.current.length); }}
          onActive={onVoice}
        />
        <Field label={m.composerLabel} {...(bare ? {} : { hint: m.composerHint })} {...(send.isError ? { error: sendError(send.error) } : {})}>
          {(control) => (
            <textarea {...control} ref={box} className="in" rows={3} {...(bare ? { placeholder: m.composerPlaceholder } : {})} maxLength={MAX_CHARS} value={text} disabled={closed} onChange={(e) => { setText(e.target.value); }} onKeyDown={(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); e.currentTarget.form?.requestSubmit(); } }} />
          )}
        </Field>
        <Button
          type="submit"
          variant="primary"
          loading={send.isPending}
          {...(bare ? { 'aria-label': m.send, reasonAs: 'tooltip' as const } : {})}
          {...(closed ? { disabledReason: m.closedReason } : empty ? { disabledReason: m.emptyReason } : {})}
        >
          {send.isPending ? m.sending : bare ? m.sendShort : m.send}
        </Button>
      </form>
      {bare && <p className="xs muted builder-ws-ai">{m.composerSafety}</p>}
    </>
  );
  return bare ? body : <Panel title={m.chatTitle} actions={<Pill tone="ai">{m.aiPill}</Pill>}>{body}</Panel>;
}
