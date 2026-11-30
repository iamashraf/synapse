import { useState } from 'react';
import { endpoints, isApiError, request } from '@/api';
import { Banner, Button, ConfirmDialog, Panel, href, useRouter } from '@/ui';
import { messages } from './messages';

const m = messages.takeOver;
type Errors = typeof m.errors;

function problemOf(error: unknown): { readonly title: string; readonly body: string } {
  const code = isApiError(error) ? error.code : undefined;
  return code !== undefined && code in m.errors ? m.errors[code as keyof Errors] : m.errors.generic;
}

/** A supervisor takes the call from the assistant or from the person on it (the app shows it only with calls.take_over; the server decides). */
export function TakeOverPanel({ callId, ended }: { readonly callId: string; readonly ended: boolean }) {
  const { navigate } = useRouter();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<{ readonly title: string; readonly body: string } | undefined>();
  const take = () => {
    setBusy(true); setProblem(undefined);
    request(endpoints.takeOver, { params: { id: callId } }).then(
      () => { navigate(href('/desk/call/:cid', { cid: callId })); }, // the desk restores the call from GET .../mine
      (error: unknown) => { setBusy(false); setProblem(problemOf(error)); },
    );
  };
  return (
    <Panel title={m.title}>
      <div className="col g3">
        <p className="xs muted">{m.caption}</p>
        <div className="row g2">
          <Button variant="sensitive" icon="headset" {...(ended ? { disabledReason: m.ended } : {})} onClick={() => { setProblem(undefined); setOpen(true); }}>{m.button}</Button>
        </div>
      </div>
      <ConfirmDialog
        open={open}
        title={m.confirmTitle}
        consequence={m.consequence}
        confirmLabel={m.confirm}
        busy={busy}
        problem={problem && <Banner tone="danger" role="alert" title={problem.title}>{problem.body}</Banner>}
        onConfirm={take}
        onCancel={() => { setOpen(false); setProblem(undefined); }}
      />
    </Panel>
  );
}
