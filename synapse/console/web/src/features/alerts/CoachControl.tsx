import { useState } from 'react';
import { endpoints, isApiError, request, type CoachCode } from '@/api';
import { Button, Field, Icon, Select, cx } from '@/ui';
import { messages } from './messages';

type Result = 'sent' | 'refused' | 'failed';
const m = messages.coach;
const codeOptions = (Object.keys(m.codes) as CoachCode[]).map((c) => ({ value: c, label: m.codes[c] }));

/** Sends one fixed coach note to the assistant on a live call. The screen shows it only with calls.coach; the server decides. */
export function CoachControl({ callId, caller }: { readonly callId: string; readonly caller: string }) {
  const [code, setCode] = useState<CoachCode>('apologise_then_answer');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result>();

  const send = () => {
    setBusy(true);
    setResult(undefined);
    request(endpoints.coachCall, { params: { id: callId }, body: { code } })
      .then(() => { setResult('sent'); })
      .catch((error: unknown) => { setResult(isApiError(error) && error.status === 409 ? 'refused' : 'failed'); })
      .finally(() => { setBusy(false); });
  };

  return (
    <div className="alerts-coach">
      <Field label={m.fieldLabel}>
        {(control) => (
          <Select {...control} aria-label={m.label(caller)} value={code} options={codeOptions}
            onValueChange={(next) => { setCode(next as CoachCode); setResult(undefined); }} />
        )}
      </Field>
      <Button size="sm" loading={busy} onClick={send}>{m.send}</Button>
      <span className={cx('xs alerts-coach-note', result === 'sent' && 'ok')} role="status">
        {result !== undefined && <><Icon name={result === 'sent' ? 'check' : 'alert'} size="sm" /> {m.results[result]}</>}
      </span>
    </div>
  );
}
