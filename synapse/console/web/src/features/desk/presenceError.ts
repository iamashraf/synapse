import { isApiError } from '@/api';
import { messages as m } from './messages';

/** The banner for a failed status change. Only an agent, and only after repeated failures, is told to tell a supervisor. */
export function presenceNotice(error: unknown, ctx: { readonly onCall: boolean; readonly failures: number; readonly isAgent: boolean }): { title: string; body: string } {
  const e = m.presence.errors;
  const status = isApiError(error) ? error.status : undefined;
  let title: string = m.presence.failed.title;
  let body: string = m.presence.failed.body;
  if (status === 422) { title = ctx.onCall ? e.onCall : e.notAllowed; body = ''; }
  else if (status === 403) { title = e.forbidden; body = ''; }
  else if (status === 401) { title = e.signedOut; body = ''; }
  else if (status === 429) { title = e.tooMany; body = ''; }
  else if (status === undefined || status >= 500) { title = e.unreachable; body = ''; }
  if (ctx.isAgent && ctx.failures >= 2) body = `${body} ${m.presence.tellSupervisor}`.trim();
  return { title, body };
}
