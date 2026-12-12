import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it } from 'vitest';
import { setTransport, type FixtureLayer } from '@/api';
import { AuthProvider } from '@/auth';
import { setFixtureUser, type FixtureUserKey } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { testQueryClient } from '@/test/helpers';
import { PrimitivesProvider, RouterProvider, ToastProvider } from '@/ui';
import { AgentInsights } from './AgentInsights';
import { insightsFixture, insightsLayer } from './fixtureApi';

const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const version = (state: string, extra: Record<string, unknown> = {}) => ({ version: 'v006', state, evidence: null, feedback: [], ...extra });
const FRONT = {
  running: 'v006', evidence: 'ok',
  versions: [
    version('candidate', { version: 'v008' }),
    version('active', {
      evidence: { calls: 42, refused: 4, handoffs: 8, guard_flags: 2, to_person: 7, scorecard: { scored_calls: 3, items: { yes: 7, partly: 2, no: 1 } } },
      feedback: [{ improve: true }, { improve: false }],
    }),
  ],
};
/** GET /api/prompts/{agent}, as the prompts route answers it (a permission check first); an agent it does not hold is a 404. */
const promptsDetail = (user: FixtureUserKey): FixtureLayer => (r) => {
  const m = /^\/api\/prompts\/([a-z_-]+)$/.exec(r.url);
  if (!m) return Promise.resolve(undefined);
  if (user === 'superuser') return Promise.resolve(reply(403, { error: { code: 'forbidden', message: 'x', ref: 'e-1' } }));
  return Promise.resolve(m[1] === 'front_door' ? reply(200, FRONT) : reply(404, { error: { code: 'not_found', message: 'x', ref: 'e-2' } }));
};

const as = (user: FixtureUserKey, scenario: 'ok' | 'error' = 'ok') => {
  insightsFixture.scenario = scenario;
  insightsFixture.calls = [];
  setFixtureUser(user);
  setTransport(async (r) => (await insightsLayer(r)) ?? (await promptsDetail(user)(r)) ?? fixtureTransport(r));
};
const shell = (ui: ReactNode) => render(
  <PrimitivesProvider>
    <QueryClientProvider client={testQueryClient()}>
      <RouterProvider><ToastProvider><AuthProvider>{ui}</AuthProvider></ToastProvider></RouterProvider>
    </QueryClientProvider>
  </PrimitivesProvider>,
);

describe('How it is doing, for one agent', () => {
  it('shows the running version counts, the scorecard and the prompt line, with a link to review', async () => {
    as('admin');
    shell(<AgentInsights agent="front_door" />);
    expect(await screen.findByText('Running version v6')).toBeTruthy();
    expect(screen.getByText('Calls').closest('dl')?.textContent).toContain('42');
    expect(screen.getByText(/Counted per call from the newest part of the audit log/)).toBeTruthy();
    expect(screen.getByText('Yes 7')).toBeTruthy();
    expect(screen.getByText('From 3 scored calls')).toBeTruthy();
    expect(screen.getByText(/2 feedback notes on the running version, 1 flagged to improve/)).toBeTruthy();
    expect(screen.getByText(/1 new version waits for review/)).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Review and release' }).getAttribute('href')).toBe('/prompts/front_door');
    expect(screen.getByRole('link', { name: 'Open agents' }).getAttribute('href')).toBe('/agents');
  });

  it('admin sees misses as counts, reasons and topics only, with a link that pre-ticks the topic', async () => {
    as('admin');
    shell(<AgentInsights agent="products_loans" />);
    expect(await screen.findByText('3 misses.')).toBeTruthy();
    expect(screen.getByText('Not in the documents')).toBeTruthy();
    expect(screen.getByText('Fees')).toBeTruthy();
    expect(screen.queryByText(/swift fee/)).toBeNull();
    expect(screen.queryByText('Newest questions')).toBeNull();
    expect(screen.getByRole('link', { name: 'Add a document for Fees' }).getAttribute('href')).toBe('/knowledge/documents?tag=fees');
    expect(screen.getByText(/has no prompt record/)).toBeTruthy();
  });

  it('a supervisor also reads the masked questions and can open the answer, but has no document link', async () => {
    as('supervisor');
    shell(<AgentInsights agent="products_loans" />);
    expect(await screen.findByText('what is the swift fee')).toBeTruthy();
    expect(screen.getByText('(asked 2 times)')).toBeTruthy();
    expect(screen.getByText('Failed a check: figures')).toBeTruthy(); // the check name sits next to its reason
    expect(screen.getAllByRole('link', { name: 'Open answer' })[0]?.getAttribute('href')).toBe(`/knowledge/answers/${'a'.repeat(32)}`);
    expect(screen.queryByRole('link', { name: /Add a document/ })).toBeNull();
  });

  it('a superuser gets the forbidden state for call counts but still sees the miss counts', async () => {
    as('superuser');
    shell(<AgentInsights agent="products_loans" />);
    expect(await screen.findByText(/needs the prompts permission/)).toBeTruthy();
    expect(await screen.findByText('3 misses.')).toBeTruthy();
  });

  it('says so when the miss read fails, and offers a retry', async () => {
    as('admin', 'error');
    shell(<AgentInsights agent="front_door" />);
    expect(await screen.findByText('Could not load knowledge misses.')).toBeTruthy();
    expect(screen.getAllByRole('button', { name: 'Try again' }).length).toBeGreaterThan(0);
  });

  it('shows an empty miss window in words', async () => {
    as('admin');
    shell(<AgentInsights agent="front_door" />);
    expect(await screen.findByText('No misses in the last 14 days.')).toBeTruthy();
  });
});
