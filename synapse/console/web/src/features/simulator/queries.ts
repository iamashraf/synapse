import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, studioLines } from '@/api';
import { useCan } from '@/auth';
import { mergeLines } from './lines';

/** The checked-in lines plus the studio lines. The studio list is extra: if it cannot be read, the checked-in lines still show. */
export function useLines() {
  const base = useQuery(apiQuery(endpoints.lines));
  const studio = useQuery({ ...apiQuery(studioLines), enabled: useCan()('studio.read'), retry: false });
  const items = base.data?.items;
  const rows = studio.data?.items;
  const merged = useMemo(() => (items ? mergeLines(items, rows ?? []) : undefined), [items, rows]);
  return { ...base, data: merged && { items: merged } };
}
