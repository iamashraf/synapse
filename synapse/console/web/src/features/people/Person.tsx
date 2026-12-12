import { useQuery } from '@tanstack/react-query';
import { apiQuery, object, recordOf, str, type Endpoint } from '@/api';
import { UntrustedText } from '@/ui/UntrustedText';

const MAX_IDS = 50;
const parse = object({ names: recordOf(str) });

const people = (ids: readonly string[]): Endpoint<'/api/people', never, ReturnType<typeof parse>> => {
  const key = [...new Set(ids)].sort().slice(0, MAX_IDS).join(',');
  return { key: `people-${key}`, method: 'GET', path: '/api/people', parse, search: `ids=${encodeURIComponent(key)}` };
};

/**
 * The names of staff ids, for the ones the signed-in user may see. An id the server leaves out stays an id:
 * a login name is half a credential pair, so the server decides who sees it.
 */
export function usePeople(ids: readonly string[]): (id: string) => string {
  const wanted = ids.filter((id) => id !== '');
  const { data } = useQuery({ ...apiQuery(people(wanted)), enabled: wanted.length > 0, staleTime: 60_000 });
  return (id) => data?.names[id] ?? id;
}

/** One staff id shown as the name the viewer may see, else the id. */
export function Person({ id }: { readonly id: string }) {
  return <UntrustedText text={usePeople([id])(id)} />;
}
