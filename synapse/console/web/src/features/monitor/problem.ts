import { isApiError } from '@/api';

export interface Problem { readonly title: string; readonly body: string }

/** The error's server code picks its entry in `errors`; any other code (or one in `skip`) gets `generic`. */
export function problemByCode(error: unknown, errors: Readonly<Record<string, Problem>> & { readonly generic: Problem }, skip: readonly string[] = ['generic']): Problem {
  const code = isApiError(error) ? error.code : undefined;
  return code !== undefined && code in errors && !skip.includes(code) ? errors[code] ?? errors.generic : errors.generic;
}
