export type ApiErrorKind =
  /** The server answered with a non-2xx status. */
  | 'http'
  /** The request never got an answer. */
  | 'network'
  | 'timeout'
  /** The caller cancelled (a screen closed, a newer query replaced this one). */
  | 'aborted'
  /** The answer did not have the expected shape. */
  | 'shape';

/**
 * The one error type the client throws. `message` is for developers and logs.
 * Never show it to a user: screens write their own sentence and may show `ref`.
 */
export class ApiError extends Error {
  constructor(
    readonly kind: ApiErrorKind,
    message: string,
    readonly status?: number,
    readonly code?: string,
    /** Support reference from the error body, such as "e-7f31c2". */
    readonly ref?: string,
    /** The error body's `details` (for example `reasons` on a refused publish). */
    readonly details?: Readonly<Record<string, unknown>>,
    /** The server's plain-words message. Screens may use it only after review; it is not trusted text. */
    readonly serverMessage?: string,
  ) {
    super(message);
    this.name = 'ApiError';
  }

  get forbidden(): boolean {
    return this.status === 403;
  }

  get unauthenticated(): boolean {
    return this.status === 401;
  }
}

export function isApiError(value: unknown): value is ApiError {
  return value instanceof ApiError;
}
