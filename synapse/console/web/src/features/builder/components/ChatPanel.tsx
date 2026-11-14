import { useState, type SubmitEvent } from 'react';
import { isApiError } from '@/api';
import { Banner, Button, EmptyState, ErrorState, Field, Panel, Pill, SkeletonRows, UntrustedText } from '@/ui';
import { messages as m } from '../messages';
import { isDown, useMessages, useSend } from '../queries';

const MAX_CHARS = 2000;

function sendError(error: unknown): string {
  if (isApiError(error) && error.code === 'secret_in_message') return m.secretError;
  if (isApiError(error) && error.status === 413) return m.tooLongError;
  return m.sendFailed;
}

export function ChatPanel({ sid, closed, onDown }: { readonly sid: string; readonly closed: boolean; readonly onDown: () => void }) {
  const thread = useMessages(sid);
  const send = useSend(sid);
  const [text, setText] = useState('');
  const empty = text.trim() === '';

  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    if (empty || closed) return;
    send.mutate(text, {
      onSuccess: () => { setText(''); },
      onError: (error) => { if (isDown(error)) onDown(); },
    });
  };

  return (
    <Panel title={m.chatTitle} actions={<Pill tone="ai">{m.aiPill}</Pill>}>
      {thread.data ? (
        thread.data.items.length === 0 ? (
          <EmptyState title={m.emptyThreadTitle}>{m.emptyThreadBody}</EmptyState>
        ) : (
          <div role="log" aria-label={m.logLabel} tabIndex={0} className="builder-log">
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
      <form onSubmit={submit} className="builder-composer">
        <Field label={m.composerLabel} hint={m.composerHint} {...(send.isError ? { error: sendError(send.error) } : {})}>
          {(control) => (
            <textarea {...control} className="in" rows={3} maxLength={MAX_CHARS} value={text} disabled={closed} onChange={(e) => { setText(e.target.value); }} />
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
