import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints } from '@/api';

export function useLines() {
  return useQuery(apiQuery(endpoints.lines));
}
