import { t, type MsgKey } from '../messages';
import type { ErrorCode } from '../transport/types';
import { Alert, Btn } from './parts';

const COPY: Partial<Record<ErrorCode, MsgKey>> = { rate: 'e_rate', too_long: 'e_too_long', refused: 'e_refused', conflict: 'e_conflict', unavailable: 'err_p', bad_request: 'e_line', too_many_calls: 'e_too_many_calls' };

/** Fixed copy per gateway code. Nothing from the server or the request is shown. A refusal (a card number typed in chat) is not a fault: neutral, no wifi. */
export function ErrorAlert({ code, title, onDismiss }: { code: ErrorCode; title: string; onDismiss: () => void }) {
  const refused = code === 'refused';
  return (
    <Alert tone={refused ? '' : 'danger'} icon={refused ? 'shield' : 'wifi'} role="alert" title={title} actions={<Btn variant="primary" onClick={onDismiss}>{t('retry')}</Btn>}>
      {t(COPY[code] ?? 'e_other')}
    </Alert>
  );
}
