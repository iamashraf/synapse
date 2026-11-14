import type { ReactNode } from 'react';
import { Banner } from './Banner';
import { Button } from './Button';
import { Icon } from './Icon';
import { messages } from './messages';
import './States.css';

interface EmptyStateProps {
  /** One sentence naming what is missing: "No calls in the last hour". */
  readonly title: string;
  /** The next useful action, in a sentence. */
  readonly children?: ReactNode;
  readonly action?: ReactNode;
}

/** Design language 9 and 10.7: one outline drawing, a title, one sentence and one action. */
export function EmptyState({ title, children, action }: EmptyStateProps) {
  return (
    <div className="empty">
      <svg className="art" viewBox="0 0 72 48" aria-hidden="true">
        <rect x="8" y="10" width="56" height="28" rx="4" />
        <path d="M8 18h56M16 28h14" />
      </svg>
      <strong>{title}</strong>
      {children !== undefined && <span className="sm">{children}</span>}
      {action}
    </div>
  );
}

interface ErrorStateProps {
  /** What failed: "Could not load recent calls." */
  readonly title: string;
  /** What still works. Never raw error text. */
  readonly children?: ReactNode;
  readonly onRetry?: () => void;
  /** Reference id the user can quote, such as "e-7f31c2". */
  readonly reference?: string | undefined;
}

export function ErrorState({ title, children, onRetry, reference }: ErrorStateProps) {
  const action =
    onRetry !== undefined || reference !== undefined ? (
      <>
        {onRetry !== undefined && (
          <Button size="sm" onClick={onRetry}>
            Try again
          </Button>
        )}
        {reference !== undefined && <span className="xs muted">Error ref {reference}</span>}
      </>
    ) : undefined;
  return (
    <Banner tone="danger" title={title} action={action}>
      {children}
    </Banner>
  );
}

interface ForbiddenStateProps {
  /** Why: "Recent calls need the supervisor role. Your role is agent." */
  readonly children: ReactNode;
}

/** A route or panel the role lacks. No data loads behind it. */
export function ForbiddenState({ children }: ForbiddenStateProps) {
  return (
    <div className="empty" role="status">
      <Icon name="lock" size="lg" />
      <strong>Not available</strong>
      <span className="sm">{children}</span>
    </div>
  );
}

interface ForbiddenNoticeProps {
  /** What is closed, as a noun phrase: "the flows page". */
  readonly what: string;
  /** Who may open it: "a supervisor or an administrator". */
  readonly needed: string;
  /** The viewer's own role: "an agent". */
  readonly yours: string;
}

/** ForbiddenState with the one sentence pattern: what needs whom, who you are, who to ask. */
export function ForbiddenNotice({ what, needed, yours }: ForbiddenNoticeProps) {
  return <ForbiddenState>{messages.forbidden(what, needed, yours)}</ForbiddenState>;
}
