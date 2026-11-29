import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { ConfirmDialog, Field, Select, useToast } from '@/ui';
import { messages } from './messages';
import { Problem } from './Problem';
import { REASONS, useRefresh, type Reason } from './queries';
import { useGuard } from './StepUp';

export interface Action {
  readonly title: string;
  readonly consequence: string;
  readonly confirmLabel: string;
  readonly danger?: boolean;
  /** Retire, disable and the kill switch record a reason code. */
  readonly withReason?: boolean;
  /** Sends the request and returns the toast that says what happened. */
  readonly run: (reason: Reason) => Promise<string>;
}

/** The confirm step of a studio action: it names the version and the environment, runs once (step-up may retry it once), then refreshes every studio read. */
/** Keep it mounted with `open` false after closing, so focus goes back to the control that opened it. */
export function ActionDialog({ action, open, onClose }: { readonly action: Action; readonly open: boolean; readonly onClose: () => void }) {
  const guard = useGuard();
  const refresh = useRefresh();
  const { push } = useToast();
  const [reason, setReason] = useState<Reason>('manual');
  const go = useMutation({
    mutationFn: () => guard(() => action.run(reason)),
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
