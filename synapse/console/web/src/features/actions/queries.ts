import { useQuery } from '@tanstack/react-query';
import { apiQuery, arrayOf, bool, literal, nullable, object, str, type Endpoint } from '@/api';
import { field } from '@/api/validate';
import { ACTIONS } from './messages';

const item = object({ at: nullable(str), action: literal(...ACTIONS), outcome: literal('done', 'refused') });
const callActions = object({ callId: field('call_id', str), items: arrayOf(item), truncated: bool });
export type CallActions = ReturnType<typeof callActions>;
export type ActionItem = CallActions['items'][number];

/** Defined here because src/api/endpoints.ts is shared. */
export const callActionsEndpoint: Endpoint<'/api/calls/{id}/actions', never, CallActions> = {
  key: 'callActions', method: 'GET', path: '/api/calls/{id}/actions', parse: callActions,
};

/** A live call refetches every 30 s (each load writes one audit row); an ended call is read once. */
export const useCallActions = (id: string, live: boolean) =>
  useQuery({ ...apiQuery(callActionsEndpoint, { params: { id } }), refetchInterval: live ? 30000 : false });
