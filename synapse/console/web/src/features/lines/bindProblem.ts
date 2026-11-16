import { isApiError, reasonsOf, staleBinding } from '@/api';
import { rolesFor } from '@/auth';
import { messages } from './messages';

const p = messages.problem;

export interface BindProblem {
  readonly kind: 'stale' | 'taken' | 'refused' | 'notFound' | 'other';
  readonly title: string;
  readonly body: string;
  readonly ref?: string | undefined;
  /** Raw reason codes of a refusal; show them through refusalLabel. */
  readonly reasons?: readonly string[] | undefined;
}

/** The sentence for a failed bind. Server text is never shown: only our own words, the reasons by label and the ref. */
export function bindProblem(error: unknown): BindProblem {
  if (!isApiError(error)) return { kind: 'other', ...p.other };
  const { status, code, ref } = error;
  const make = (kind: BindProblem['kind'], text: { readonly title: string; readonly body: string }, reasons?: readonly string[]): BindProblem => ({ kind, ...text, ref, ...(reasons ? { reasons } : {}) });
  if (code === 'number_taken') return make('taken', p.taken);
  if (staleBinding(error)) return make('stale', p.stale);
  if (code === 'bind_refused') return make('refused', p.refused, reasonsOf(error) ?? []);
  if (code === 'flows_busy') return make('other', p.flowsBusy);
  if (status === 404) return make('notFound', p.notFound);
  if (status === 400) return make('other', p.invalid);
  if (status === 403) return make('other', code === 'csrf_invalid' ? p.csrf : p.forbidden(rolesFor('lines.bind')));
  if (status === 401) return make('other', p.signedOut);
  if (status === 429) return make('other', p.busy);
  if (status === 503) return make('other', code === 'not_configured' ? p.notConfigured : p.down);
  if (error.kind === 'network' || error.kind === 'timeout') return make('other', p.network);
  return make('other', p.other);
}
