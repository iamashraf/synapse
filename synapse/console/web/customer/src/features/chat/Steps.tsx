import { t } from '../../messages';
import type { Expect } from '../../transport/types';
import { Icon } from '../../ui/Icon';

const ORDER = ['id', 'dob', 'code'] as const;

export function Steps({ expect }: { expect: Expect }) {
  const now = ORDER.findIndex((o) => o === expect);
  if (now < 0) return null;
  return (
    <ol className="steps" aria-label={t('steps_label')}>
      {ORDER.map((o, i) => (
        <li key={o} className={i < now ? 'done' : ''} {...(i === now ? { 'aria-current': 'step' as const } : {})}>
          <Icon name={i < now ? 'check' : i === now ? 'clock' : 'unlock'} small />
          {i + 1}. {t(`step_${o}`)} <span className="sr">{i < now ? t('step_done') : i === now ? t('step_now') : ''}</span>
        </li>
      ))}
    </ol>
  );
}
