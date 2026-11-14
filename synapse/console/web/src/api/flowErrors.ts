import { isApiError } from './errors';
import { parseIssue } from './schemas';
import type { FlowIssue } from './types';
import { arrayOf, str } from './validate';

/** Typed readers for the contract's 4xx bodies. Each returns undefined when the code or the details shape is wrong. */
const hasCode = (error: unknown, ...codes: string[]) => isApiError(error) && error.code !== undefined && codes.includes(error.code);

function detail<T>(error: unknown, key: string, parse: (value: unknown) => T): T | undefined {
  if (!isApiError(error)) return undefined;
  try {
    return parse(error.details?.[key]);
  } catch {
    return undefined;
  }
}

export const staleBase = (error: unknown): boolean => hasCode(error, 'stale_base');
export const staleBinding = (error: unknown): boolean => hasCode(error, 'stale_binding');

/** The issues of a 400 `invalid_flow`. */
export const issuesOf = (error: unknown): FlowIssue[] | undefined =>
  hasCode(error, 'invalid_flow') ? detail(error, 'issues', arrayOf(parseIssue)) : undefined;

/** The reasons of a 409 `publish_refused` or `bind_refused`. */
export const reasonsOf = (error: unknown): string[] | undefined =>
  hasCode(error, 'publish_refused', 'bind_refused') ? detail(error, 'reasons', arrayOf(str)) : undefined;
