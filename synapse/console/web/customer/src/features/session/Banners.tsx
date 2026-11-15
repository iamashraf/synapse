import { t } from '../../messages';
import { Alert, Btn } from '../../ui/parts';
import { Icon } from '../../ui/Icon';

/** The page-level notice when the services are down. The fixed line stays visible. */
export function Unavailable({ onCheck }: { onCheck: () => void }) {
  return (
    <Alert className="first" tone="danger" icon="alert" role="alert" title={t('down_h')} actions={<Btn onClick={onCheck}>{t('down_try')}</Btn>}>
      {t('down_p')} <a href="tel:08005550100" className="mono">{t('down_num')}</a>
    </Alert>
  );
}

export function Expired({ onRestart }: { onRestart: () => void }) {
  return (
    <div className="card">
      <h2><Icon name="clock" /> {t('exp_h')}</h2>
      <p>{t('exp_p')}</p>
      <div className="row mt-4"><Btn variant="primary" onClick={onRestart}>{t('exp_btn')}</Btn></div>
    </div>
  );
}
