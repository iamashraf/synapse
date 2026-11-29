import { isApiError } from '@/api';
import { Banner, Button, UntrustedText } from '@/ui';
import { messages } from './messages';
import { useRefresh } from './queries';
import { StepUpCancelled } from './StepUp';

const m = messages.problem;

/** The console's error codes, with the status as a fallback so a studio code passed through still reads right. */
export function problemKind(error: unknown): 'stale' | 'conflict' | 'invalid' | 'forbidden' | 'step_up' | 'other' {
  if (!isApiError(error)) return 'other';
  if (error.code === 'step_up_required') return 'step_up';
  if (error.code === 'stale' || error.status === 412) return 'stale';
  if (error.code === 'conflict' || error.status === 409) return 'conflict';
  if (error.code === 'invalid' || error.status === 400) return 'invalid';
  if (error.status === 403) return 'forbidden';
  return 'other';
}

interface IssueLike { readonly code?: unknown; readonly path?: unknown; readonly message?: unknown }
const issuesOf = (error: unknown): readonly IssueLike[] => {
  const list = isApiError(error) ? error.details?.['issues'] : undefined;
  return Array.isArray(list) ? list.filter((i): i is IssueLike => typeof i === 'object' && i !== null) : [];
};
const textOf = (value: unknown) => (typeof value === 'string' ? value : '');

/** A list of the studio's issues: the message is staff text, so it goes through UntrustedText. */
export function IssueList({ issues }: { readonly issues: readonly IssueLike[] }) {
  return (
    <ul className="wf-issues">
      {issues.map((issue, i) => (
        <li key={`${textOf(issue.code)}-${String(i)}`}>
          {textOf(issue.message) !== '' && <UntrustedText text={textOf(issue.message)} />} {textOf(issue.path) !== '' && <code className="xs">{textOf(issue.path)}</code>} <code className="xs">{textOf(issue.code)}</code>
        </li>
      ))}
    </ul>
  );
}

/** One banner for a failed studio action. A cancelled step-up shows nothing: the person chose not to go on. */
export function Problem({ error }: { readonly error: unknown }) {
  const refresh = useRefresh();
  if (error === null || error === undefined || error instanceof StepUpCancelled) return null;
  const ref = isApiError(error) && error.ref !== undefined ? m.ref(error.ref) : null;
  const kind = problemKind(error);
  if (kind === 'stale') {
    return (
      <Banner tone="danger" title={m.stale.title} action={<Button size="sm" onClick={() => { void refresh(); }}>{m.reload}</Button>}>
        {m.stale.body} {ref}
      </Banner>
    );
  }
  if (kind === 'conflict') {
    const refusal = isApiError(error) ? error.details?.['refusal'] : undefined;
    const issues = issuesOf(error);
    return (
      <Banner tone="danger" title={m.conflict}>
        <span>{typeof refusal === 'string' ? (m.refusals[refusal] ?? m.unknownRefusal) : m.unknownRefusal}</span> {ref}
        {issues.length > 0 && <IssueList issues={issues} />}
      </Banner>
    );
  }
  if (kind === 'invalid') {
    const issues = issuesOf(error);
    return (
      <Banner tone="danger" title={issues.length > 0 ? m.invalid(issues.length) : m.invalidNone}>
        {ref}
        {issues.length > 0 && <IssueList issues={issues} />}
      </Banner>
    );
  }
  return <Banner tone="danger" title={kind === 'forbidden' ? m.forbidden : kind === 'step_up' ? m.stepUp : m.other}>{ref}</Banner>;
}
