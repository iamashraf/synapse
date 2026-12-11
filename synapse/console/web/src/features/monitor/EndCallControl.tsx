import { useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError, request } from '@/api';
import { Banner, Button, ConfirmDialog, Panel } from '@/ui';
import { messages } from './messages';

const m = messages.endCall;
type Errors = typeof m.errors;

function problemOf(error: unknown): { readonly title: string; readonly body: string } {
  const code = isApiError(error) ? error.code : undefined;
  return code !== undefined && code in m.errors ? m.errors[code as keyof Errors] : m.errors.generic;
}

/** A supervisor ends a stale or stuck call. Irreversible, so it asks first; a call that has ended offers nothing (the app shows it only with calls.end; the server decides). */
export function EndCallControl({ callId, ended, size, callerLabel }: { readonly callId: string; readonly ended: boolean; readonly size?: 'sm'; readonly callerLabel?: string }) {
  const client = useQueryClient();
  const anchor = useRef<HTMLSpanElement>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<{ readonly title: string; readonly body: string } | undefined>();
  if (ended) return null;
  const end = () => {
    setBusy(true); setProblem(undefined);
    request(endpoints.endCall, { params: { id: callId } }).then(
      () => {
        // The row goes away with the call: send focus to its table, after the dialog has handed focus back.
        const list = anchor.current?.closest<HTMLElement>('.tblwrap');
        setBusy(false); setOpen(false);
        for (const key of [['queueOverview'], [endpoints.calls.key], apiQuery(endpoints.call, { params: { id: callId } }).queryKey]) void client.invalidateQueries({ queryKey: key });
        setTimeout(() => { list?.focus(); }, 0);
      },
      (error: unknown) => { setBusy(false); setProblem(problemOf(error)); },
    );
  };
  return (
    <span ref={anchor}>
      <Button variant="sensitive" icon="stop" {...(size ? { size } : {})} {...(callerLabel ? { 'aria-label': m.buttonLabel(callerLabel) } : {})} onClick={() => { setProblem(undefined); setOpen(true); }}>{m.button}</Button>
      <ConfirmDialog
        open={open}
        title={m.title}
        consequence={m.consequence}
        confirmLabel={m.button}
        tone="danger"
        busy={busy}
        problem={problem && <Banner tone="danger" role="alert" title={problem.title}>{problem.body}</Banner>}
        onConfirm={end}
        onCancel={() => { setOpen(false); setProblem(undefined); }}
      />
    </span>
  );
}

/** The call detail's panel: the control, with a line saying why it is not offered once the call has ended. */
export function EndCallPanel({ callId, ended }: { readonly callId: string; readonly ended: boolean }) {
  return (
    <Panel title={m.title}>
      <div className="col g3">
        <p className="xs muted">{ended ? m.ended : m.caption}</p>
        <div className="row g2"><EndCallControl callId={callId} ended={ended} /></div>
      </div>
    </Panel>
  );
}
