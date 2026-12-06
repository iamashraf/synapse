import type { Endpoint } from '@/api';

export interface ActivateBody {
  readonly username: string;
  readonly inviteCode: string;
  readonly newPassword: string;
}

/** Public: no session, no cookie set. 204 on success. */
export const activateEndpoint: Endpoint<'/api/activate', ActivateBody, undefined> = {
  key: 'activate',
  method: 'POST',
  path: '/api/activate',
  parse: () => undefined,
};
