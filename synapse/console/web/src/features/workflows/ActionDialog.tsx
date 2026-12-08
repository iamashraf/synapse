import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { ConfirmDialog, Field, Input, Select, useToast } from '@/ui';
import { messages } from './messages';
import { Problem } from './Problem';
import { REASONS, useRefresh, type Reason } from './queries';
import { useGuard } from '@/auth';

export interface Action {
  readonly title: string;
  readonly consequence: string;
  readonly confirmLabel: string;
  readonly danger?: boolean;
  /** Retire, disable and the kill switch record a reason code. */
  readonly withReason?: boolean;
  /** A traffic split asks for the percent of calls. */
  readonly withShare?: boolean;
  /** Sends the request and returns the toast that says what happened. */
  readonly run: (reason: Reason, share: number) => Promise<string>;
}

/** The confirm step of a studio action: it names the version and the environment, runs once (step-up may retry it once), then refreshes every studio read. */
/** Keep it mounted with `open` false after closing, so focus goes back to the control that opened it. */
export function ActionDialog({ action, open, onClose }: { readonly action: Action; readonly open: boolean; readonly onClose: () => void }) {
  const guard = useGuard();
  const refresh = useRefresh();
  const { push } = useToast();
  const [reason, setReason] = useState<Reason>('manual');
  const [share, setShare] = useState('10');
  const percent = Math.min(100, Math.max(1, Math.round(Number(share)) || 1));
  const go = useMutation({
    mutationFn: () => guard(() => action.run(reason, percent), action.title.charAt(0).toLowerCase() + action.title.slice(1)),
    onSuccess: async (title) => {
      await refresh();
      push({ tone: 'success', title });
      onClose();
    },
    onError: () => { void refresh(); },
  });
  return (
    <ConfirmDialog
      open={open}
      title={action.title}
      consequence={action.consequence}
      confirmLabel={action.confirmLabel}
      tone={action.danger === true ? 'danger' : 'default'}
      busy={go.isPending}
      problem={go.isError ? <Problem error={go.error} /> : null}
      onConfirm={() => { go.mutate(); }}
      onCancel={onClose}
    >
      {action.withShare === true && (
        <Field label={messages.share.label} hint={messages.share.hint}>
          {(control) => <Input {...control} type="number" min={1} max={100} value={share} onChange={(e) => { setShare(e.target.value); }} />}
        </Field>
      )}
      {action.withReason === true && (
        <Field label={messages.reason.label} hint={messages.reason.hint}>
          {(control) => (
            <Select {...control} value={reason} options={REASONS.map((r) => ({ value: r, label: messages.reasons[r] }))}
              onValueChange={(v) => { const found = REASONS.find((r) => r === v); if (found) setReason(found); }} />
          )}
        </Field>
      )}
    </ConfirmDialog>
  );
}
