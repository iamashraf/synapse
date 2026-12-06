import { cx } from './cx';
import { Icon } from './Icon';

export interface PasswordRulesMessages<R extends string> {
  readonly rulesTitle: string;
  readonly rulesLabel: string;
  readonly rules: Readonly<Record<R, string>>;
  readonly met: string;
  readonly unmet: string;
  readonly failed: string;
}

interface PasswordRulesProps<R extends string> {
  readonly reasons: readonly R[];
  /** Which rules the typed password meets now (the screen's own checkPassword). */
  readonly met: Readonly<Record<R, boolean>>;
  /** Rules the server refused. */
  readonly failed: readonly R[];
  readonly messages: PasswordRulesMessages<R>;
  readonly className: string;
}

/** The live rule list: icon and words for met, not met yet, and refused by the server. Never colour alone. */
export function PasswordRules<R extends string>({ reasons, met, failed, messages, className }: PasswordRulesProps<R>) {
  return (
    <div className={className}>
      <h2>{messages.rulesTitle}</h2>
      <ul aria-label={messages.rulesLabel}>
        {reasons.map((reason) => {
          const state = failed.includes(reason) ? 'fail' : met[reason] ? 'met' : 'unmet';
          return (
            <li key={reason} className={cx(state)} data-state={state}>
              <Icon name={state === 'met' ? 'check' : state === 'fail' ? 'x' : 'minus'} />
              <span>{messages.rules[reason]}</span>
              <span className="sr">{state === 'met' ? messages.met : state === 'fail' ? messages.failed : messages.unmet}</span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
