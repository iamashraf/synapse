import { useRef, useState, type SubmitEvent } from 'react';
import type { UseQueryResult } from '@tanstack/react-query';
import { isApiError, type ChatMessages } from '@/api';
import { Banner, Button, EmptyState, ErrorState, Field, Panel, Pill, SkeletonRows, UntrustedText } from '@/ui';
import { messages as m } from '../messages';
import { isDown, useSend } from '../queries';

const MAX_CHARS = 2000;

/** The gateway folds the studio's refusals into bad_request (400, a secret in the message) and conflict (409, a turn pending or the chat ended). */
function sendError(error: unknown): string {
  if (isApiError(error) && error.status === 400) return m.secretError;
  if (isApiError(error) && error.status === 409) return m.busyError;
  return m.sendFailed;
}

/** Where the last turn stands, read from the thread: the assistant's own code says limit or unavailable. */
export function jobOf(items: ChatMessages['items']): 'working' | 'done' | 'refused' | 'unavailable' | 'unconfigured' | null {
  const last = items[items.length - 1];
  if (last === undefined) return null;
  if (last.role === 'admin') return 'working';
  return last.code === 'limit' ? 'refused' : last.code === 'unavailable' ? 'unavailable' : last.code === 'no_key' ? 'unconfigured' : 'done';
}

function Job({ items }: { readonly items: ChatMessages['items'] }) {
  const job = jobOf(items);
  if (job === null) return null;
  const last = items[items.length - 1];
  const text = { working: m.jobWorking, done: m.jobDone, refused: m.jobRefused, unavailable: m.jobUnavailable, unconfigured: m.jobUnconfigured }[job];
  return (
    <div role="status" aria-label={m.jobLabel} className="builder-job">
      <Pill tone={job === 'done' ? 'verified' : job === 'working' ? 'unverified' : 'danger'}>{m.job[job]}</Pill> <span className="sm">{text}</span>
      {last?.code != null && <> <code className="xs">{m.reasonCode(last.code)}</code></>}
    </div>
  );
}

export function ChatPanel({ sid, thread, onDown }: { readonly sid: string; readonly thread: UseQueryResult<ChatMessages>; readonly onDown: (error: unknown) => void }) {
  const send = useSend(sid);
  const [text, setText] = useState('');
  const empty = text.trim() === '';
  const box = useRef<HTMLTextAreaElement>(null);
  const closed = thread.data?.items.some((i) => i.code === 'limit') ?? false;

  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    if (empty || closed) return;
    send.mutate(text, {
      onSuccess: () => { setText(''); box.current?.focus(); },
      onError: onDown,
    });
  };

  return (
    <Panel title={m.chatTitle} actions={<Pill tone="ai">{m.aiPill}</Pill>}>
      {thread.data ? (
        thread.data.items.length === 0 ? (
          <EmptyState title={m.emptyThreadTitle}>{m.emptyThreadBody}</EmptyState>
        ) : (
          <div role="log" aria-live="polite" aria-label={m.logLabel} tabIndex={0} className="builder-log">
            <ol className="builder-turns">
              {thread.data.items.map((item) => (
                <li key={item.id} data-who={item.role} className="builder-turn">
                  <b>{item.role === 'admin' ? m.you : m.assistant}</b>
                  <UntrustedText text={item.text} />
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
      {thread.data !== undefined && <Job items={thread.data.items} />}
      <form onSubmit={submit} className="builder-composer">
        <Field label={m.composerLabel} hint={m.composerHint} {...(send.isError ? { error: sendError(send.error) } : {})}>
          {(control) => (
            <textarea {...control} ref={box} className="in" rows={3} maxLength={MAX_CHARS} value={text} disabled={closed} onChange={(e) => { setText(e.target.value); }} onKeyDown={(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); e.currentTarget.form?.requestSubmit(); } }} />
          )}
        </Field>
        <Button
          type="submit"
          variant="primary"
          loading={send.isPending}
          {...(closed ? { disabledReason: m.closedReason } : empty ? { disabledReason: m.emptyReason } : {})}
        >
          {send.isPending ? m.sending : m.send}
        </Button>
      </form>
    </Panel>
  );
}
