import { t, type MsgKey } from '../messages';
import type { ErrorCode } from '../transport/types';
import type { IconName } from './Icon';
import { Alert, Btn } from './parts';

const COPY: Partial<Record<ErrorCode, MsgKey>> = { rate: 'e_rate', too_long: 'e_too_long', refused: 'e_refused', conflict: 'e_conflict', unavailable: 'err_p', bad_request: 'e_line', too_many_calls: 'e_too_many_calls' };
/** A refusal (a card number typed in chat) or a limit is not a fault: neutral, with its own icon, no wifi. */
const NEUTRAL: Partial<Record<ErrorCode, IconName>> = { refused: 'shield', rate: 'clock', too_long: 'chat' };

/** Fixed copy per gateway code. Nothing from the server or the request is shown. */
export function ErrorAlert({ code, title, onDismiss }: { code: ErrorCode; title: string; onDismiss: () => void }) {
  const neutral = NEUTRAL[code];
  return (
    <Alert tone={neutral ? '' : 'danger'} icon={neutral ?? 'wifi'} role="alert" title={title} actions={<Btn variant="primary" onClick={onDismiss}>{t('retry')}</Btn>}>
      {t(COPY[code] ?? 'e_other')}
    </Alert>
  );
}
