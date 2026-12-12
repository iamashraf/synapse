import { useState } from 'react';
import { endpoints, request } from '@/api';
import { Banner, Button, ConfirmDialog, Panel, href, useRouter } from '@/ui';
import { messages } from './messages';
import { problemByCode, type Problem } from './problem';

const m = messages.takeOver;

/** A supervisor takes the call from the assistant or from the person on it (the app shows it only with calls.take_over; the server decides). */
export function TakeOverPanel({ callId, ended }: { readonly callId: string; readonly ended: boolean }) {
  const { navigate } = useRouter();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | undefined>();
  const take = () => {
    setBusy(true); setProblem(undefined);
    request(endpoints.takeOver, { params: { id: callId } }).then(
      () => { navigate(href('/desk/call/:cid', { cid: callId })); },
      (error: unknown) => { setBusy(false); setProblem(problemByCode(error, m.errors)); },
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
