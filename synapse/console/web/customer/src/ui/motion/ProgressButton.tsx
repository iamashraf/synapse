import type { ButtonHTMLAttributes, Ref } from 'react';
import { Icon, type IconName } from '../Icon';

export type Phase = 'idle' | 'sending' | 'delivered' | 'answered';

/**
 * A submit button that shows where the action really is. Each phase is a state the page knows (for example sent,
 * delivered, answered); the bar fills one segment per phase reached and is never a made-up percentage. The button
 * keeps its width, so the label can change without the row moving. A polite status line says each change once.
 */
export function ProgressButton({ phase, order, labels, icon, ...rest }: { phase: Phase; order: readonly Phase[]; labels: Readonly<Record<Phase, string>>; icon?: IconName; ref?: Ref<HTMLButtonElement> } & Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'children'>) {
  const reached = phase === 'idle' ? 0 : order.indexOf(phase) + 1;
  return (
    <>
      <button type="submit" {...rest} className="btn primary pbtn magnet" data-phase={phase} aria-busy={phase === 'sending' || undefined}>
        {icon ? <Icon name={icon} /> : null}
        {labels[phase]}
        <span className="pbar" aria-hidden="true">{order.map((p, i) => <i key={p} className={i < reached ? 'on' : ''} />)}</span>
      </button>
      <span className="sr" role="status" aria-live="polite">{phase === 'idle' ? '' : labels[phase]}</span>
    </>
  );
}
