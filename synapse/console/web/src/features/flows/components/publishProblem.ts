import { isApiError, reasonsOf } from '@/api';
import { rolesFor } from '@/auth';
import { messages } from '../messages';

const p = messages.publish.problem;

export interface PublishProblem {
  readonly title: string;
  readonly body: string;
  readonly ref?: string | undefined;
  /** Raw reason codes of a refusal; show them through refusalLabel. */
  readonly reasons?: readonly string[] | undefined;
  /** The gate's own sentence, shown word for word: only for `graph_engine_off`, whose text names the switch to turn on. */
  readonly gate?: string | undefined;
}

/** The sentence for a failed publish or reject. Server text is never shown: only our own words, the reasons by label and the ref. */
export function publishProblem(error: unknown): PublishProblem {
  if (!isApiError(error)) return p.other;
  const { status, code, ref } = error;
  const make = (text: { readonly title: string; readonly body: string }, reasons?: readonly string[]): PublishProblem => ({ ...text, ref, ...(reasons ? { reasons } : {}) });
  if (code === 'publish_refused') {
    const reasons = reasonsOf(error) ?? [];
    if (reasons.includes('graph_engine_off') && error.serverMessage !== undefined) return { ...make(p.engineOff), gate: error.serverMessage };
    return make(p.refused, reasons);
  }
  if (code === 'sha_mismatch') return make(p.changed);
  if (code === 'flows_busy') return make(p.flowsBusy);
  if (status === 404) return make(p.notFound);
  if (status === 403) return make(code === 'csrf_invalid' ? p.csrf : p.forbidden(rolesFor('flows.publish')));
  if (status === 401) return make(p.signedOut);
  if (status === 429) return make(p.busy);
  if (status === 503) return make(code === 'not_configured' ? p.notConfigured : p.down);
  if (error.kind === 'network' || error.kind === 'timeout') return make(p.network);
  return make(p.other);
}
