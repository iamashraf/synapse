import { beforeEach, describe, expect, it } from 'vitest';
import { request } from './client';
import { endpoints, routeCatalogue } from './endpoints';
import { setFixtureUser } from './fixtures/control';
import { fixtureGraph } from './fixtures/data';

const label = (route: { method: string; path: string }) => `${route.method} ${route.path}`;

/** The calls and events routes belong to T1b. */
const LATER = (route: { path: string }) => route.path.startsWith('/api/calls') || route.path === '/api/events';

const graph = fixtureGraph('card-lost');
const ids = { name: 'card-lost', version: 'v002' };

/** One valid call per endpoint, as admin. Each answer is parsed by the endpoint's own parser inside request(). */
const calls: Readonly<Record<string, () => Promise<unknown>>> = {
  login: () => request(endpoints.login, { body: { username: 'ari', password: 'fixture-pass' } }),
  logout: () => request(endpoints.logout),
  me: () => request(endpoints.me),
  catalogue: () => request(endpoints.catalogue),
  flows: () => request(endpoints.flows),
  flowVersion: () => request(endpoints.flowVersion, { params: ids }),
  validateFlow: () => request(endpoints.validateFlow, { body: { graph } }),
  createDraft: () => request(endpoints.createDraft, { params: { name: 'card-lost' }, body: { graph, base: { version: 'v003', sha256: 'x' } } }),
  publishVersion: () => request(endpoints.publishVersion, { params: ids, body: { sha256: 'x' } }),
  rejectVersion: () => request(endpoints.rejectVersion, { params: ids, body: { reason: 'no' } }),
  lines: () => request(endpoints.lines),
  bindLine: () =>
    request(endpoints.bindLine, {
      params: { id: 'main' },
      body: { flow: 'card-lost', version: 'v003', expected: { flow: 'card-lost', version: 'v002' } },
    }),
};

describe('contract coverage', () => {
  beforeEach(() => {
    setFixtureUser('admin');
  });

  const covered = routeCatalogue.filter((route) => !LATER(route));

  it('gives every contract route (except calls and events) an endpoint and a call', () => {
    for (const route of covered) {
      const found = Object.entries(endpoints).find(([, endpoint]) => label(endpoint) === label(route));
      expect(found, `${label(route)} has no endpoint`).toBeDefined();
      expect(Object.keys(calls), `${label(route)} has no contract call`).toContain(found?.[0]);
    }
  });

  it.each(covered.map((route) => [label(route)] as const))('serves %s from fixtures and the answer parses', async (name) => {
    const key = Object.entries(endpoints).find(([, endpoint]) => label(endpoint) === name)?.[0] ?? '';
    expect(calls[key]).toBeDefined();
    await calls[key]?.();
  });
});
