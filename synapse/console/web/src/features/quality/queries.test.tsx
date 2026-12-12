import { QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it } from 'vitest';
import { setFixtureLatency, setFixtureUser } from '@/api/fixtures/control';
import { testQueryClient } from '@/test/helpers';
import { resetQualityFixtures } from './fixtureApi';
import { reviewKey, useReview } from './queries';

describe('useReview', () => {
  it('does not read again on window focus: each read writes an audit row', async () => {
    setFixtureUser('supervisor'); resetQualityFixtures(); setFixtureLatency(0);
    const client = testQueryClient();
    const wrapper = ({ children }: { readonly children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
    const { result } = renderHook(() => useReview('q-1001'), { wrapper });
    await waitFor(() => { expect(result.current.isSuccess).toBe(true); });
    expect(client.getQueryCache().find({ queryKey: reviewKey('q-1001') })?.observers[0]?.options.refetchOnWindowFocus).toBe(false);
  });
});
