import { cx, Icon } from '@/ui';
import { messages } from './messages';
import { checkPassword, reasons, type Reason } from './rules';

/** The live rule list: icon and words for met, not met yet, and refused by the server. Never colour alone. */
export function PasswordRules({ username, password, current, failed }: { readonly username: string; readonly password: string; readonly current: string; readonly failed: readonly Reason[] }) {
  const met = checkPassword(username, password, current);
  return (
    <div className="set-rules">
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
