import { t, type MsgKey } from '../messages';
import type { ErrorCode } from '../transport/types';
import { Alert, Btn } from './parts';

const COPY: Partial<Record<ErrorCode, MsgKey>> = { rate: 'e_rate', too_long: 'e_too_long', refused: 'e_refused', conflict: 'e_conflict', wrong_pin: 'e_wrong_pin', unavailable: 'err_p', bad_request: 'e_line' };

/** Fixed copy per gateway code. Nothing from the server or the request is shown. */
export function ErrorAlert({ code, title, onDismiss }: { code: ErrorCode; title: string; onDismiss: () => void }) {
  return (
    <Alert tone="danger" icon="wifi" role="alert" title={title} actions={<Btn variant="primary" onClick={onDismiss}>{t('retry')}</Btn>}>
      {t(COPY[code] ?? 'e_other')}
    </Alert>
  );
}
