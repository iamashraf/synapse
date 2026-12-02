import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setTransport, type TransportRequest } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { setFixtureUser, type FixtureUserKey } from '@/api/fixtures/control';
import { AuthProvider, useSession } from '@/auth';
import { testQueryClient } from '@/test/helpers';
import { RouterProvider, ToastProvider } from '@/ui';
import { ActionsSlot, CostSlot, MonitorSlot } from './CallDetailRoute';

const Ready = () => (useSession().status === 'ready' ? <><CostSlot callId={'a'.repeat(32)} /><ActionsSlot callId={'a'.repeat(32)} live={false} /><MonitorSlot callId={'a'.repeat(32)} ended={false} /></> : <span>loading</span>);

async function open(as: FixtureUserKey) {
  setFixtureUser(as);
  const seen: TransportRequest[] = [];
  setTransport((r) => { seen.push(r); return fixtureTransport(r); });
  render(<QueryClientProvider client={testQueryClient()}><AuthProvider><RouterProvider><ToastProvider><Ready /></ToastProvider></RouterProvider></AuthProvider></QueryClientProvider>);
  await waitFor(() => { expect(seen.some((r) => r.url === '/api/me')).toBe(true); });
  return seen;
}

describe('call cost slot', () => {
  it('shows the cost panel to a session with calls.watch', async () => {
    await open('supervisor');
    expect(await screen.findByText('LLM cost')).toBeTruthy();
  });

  it('renders nothing and asks for nothing without calls.watch (mutant: no can() gate)', async () => {  // admin holds no calls.*
    const seen = await open('admin');
    await new Promise((r) => setTimeout(r, 100));
    expect(screen.queryByText('LLM cost')).toBeNull();
    expect(seen.some((r) => r.url.includes('/cost'))).toBe(false);
  });

  it('asks for refusals only with calls.watch', async () => {
    const seen = await open('supervisor');
    await waitFor(() => { expect(seen.some((r) => r.url.includes('/refusals'))).toBe(true); });
    const none = await open('admin');
    await new Promise((r) => setTimeout(r, 100));
    expect(none.some((r) => r.url.includes('/refusals'))).toBe(false);
  });

  it('shows the explain panel and asks for it only with calls.watch', async () => {
    const seen = await open('supervisor');
    expect(await screen.findByRole('table', { name: 'Turns to explain' })).toBeTruthy();
    expect(seen.some((r) => r.url.includes('/explain'))).toBe(true);
    const none = await open('admin');
    await new Promise((r) => setTimeout(r, 100));
    expect(none.some((r) => r.url.includes('/explain'))).toBe(false);
  });

  it('shows the turns panel and asks for turns only with calls.watch', async () => {
    const seen = await open('supervisor');
    expect(await screen.findByRole('table', { name: 'Turn timings' })).toBeTruthy();
    expect(seen.some((r) => r.url.includes('/turns'))).toBe(true);
    const none = await open('admin');
    await new Promise((r) => setTimeout(r, 100));
    expect(none.some((r) => r.url.includes('/turns'))).toBe(false);
  });
});

describe('take-over slot', () => {
  it('shows the take-over panel only with calls.take_over (mutant: no can() gate)', async () => {
    await open('supervisor');
    expect(await screen.findByRole('heading', { name: 'Take over this call' })).toBeTruthy();
  });
  it.each(['agent', 'admin'] as const)('shows nothing to %s', async (who) => {
    await open(who);
    await new Promise((r) => setTimeout(r, 100));
    expect(screen.queryAllByText('Take over this call')).toHaveLength(0);
  });
});
