import type { Endpoint } from '@/api';

export interface ActivateBody {
  readonly username: string;
  /** Sent as invite_code. The server ignores dashes and case. */
  readonly inviteCode: string;
  /** Sent as new_password. */
  readonly newPassword: string;
}

/** Public: no session, no cookie set. 204 on success. A local copy: api/endpoints.ts is not ours to edit. */
export const activateEndpoint: Endpoint<'/api/activate', ActivateBody, undefined> = {
  key: 'activate',
  method: 'POST',
  path: '/api/activate',
  parse: () => undefined,
};
