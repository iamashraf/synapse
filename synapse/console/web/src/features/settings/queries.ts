import type { Endpoint } from '@/api';

export interface ChangePasswordBody {
  readonly current: string;
  readonly new: string;
}

/**
 * 204 on success, and the server then sets a NEW session cookie and CSRF token. 401 `invalid_credentials`
 * means the current password was wrong, not that the session is gone. A local copy: api/endpoints.ts is not ours to edit.
 */
export const changePasswordEndpoint: Endpoint<'/api/me/password', ChangePasswordBody, undefined> = {
  key: 'changePassword',
  method: 'POST',
  path: '/api/me/password',
  parse: () => undefined,
};
