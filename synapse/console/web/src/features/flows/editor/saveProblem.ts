import { isApiError, issuesOf, staleBase, type FlowIssue } from '@/api';
import { rolesFor } from '@/auth';
import { messages } from '../messages';

const p = messages.editor.save.problem;

export interface SaveProblem {
  readonly kind: 'stale' | 'invalid' | 'other';
  readonly title: string;
  readonly body: string;
  /** Support reference from the server. */
  readonly ref?: string | undefined;
  readonly issues?: readonly FlowIssue[] | undefined;
}

/** The sentence for a failed save. Server text (`message`) is never shown: only our own words and the ref. */
export function saveProblem(error: unknown): SaveProblem {
  if (!isApiError(error)) return { kind: 'other', ...p.other };
  const { status, code, ref } = error;
  const make = (kind: SaveProblem['kind'], text: { readonly title: string; readonly body: string }, issues?: readonly FlowIssue[]): SaveProblem => ({ kind, ...text, ref, ...(issues ? { issues } : {}) });
  if (staleBase(error) || code === 'stale') return make('stale', p.stale);
  if (code === 'flows_busy') return make('other', p.flowsBusy);
  if (code === 'invalid_flow') {
    const issues = issuesOf(error);
    return make('invalid', issues ? p.invalid : p.invalidNoList, issues);
  }
  if (status === 403) return make('other', code === 'csrf_invalid' ? p.csrf : p.forbidden(rolesFor('flows.draft')));
  if (status === 401) return make('other', p.signedOut);
  if (status === 429) return make('other', p.busy);
  if (status === 503) return make('other', code === 'not_configured' ? p.notConfigured : p.down);
  if (error.kind === 'network' || error.kind === 'timeout') return make('other', p.network);
  return make('other', p.other);
}
