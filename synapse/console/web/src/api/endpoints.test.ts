import { describe, expect, it } from 'vitest';
import { assistantRoutes, endpoints, foundationRoutes, hitlRoutes, monitorRoutes, retrievalRoutes, routeCatalogue } from './endpoints';

const sources = import.meta.glob<string>('/src/**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true });

/** slice-api-contract.md v1.2, written out again here so a drift in either place fails. */
const CONTRACT = [
  'POST /api/login', 'POST /api/logout', 'GET /api/me', 'GET /api/catalogue', 'GET /api/flows',
  'GET /api/flows/{name}/versions/{version}', 'POST /api/flows/validate', 'POST /api/flows/{name}/drafts',
  'POST /api/flows/{name}/versions/{version}/publish', 'POST /api/flows/{name}/versions/{version}/reject',
  'GET /api/lines', 'GET /api/lines/shadowed', 'POST /api/lines/{id}/bind','GET /api/calls', 'GET /api/calls/{id}', 'GET /api/events',
];

const label = (route: { method: string; path: string }) => `${route.method} ${route.path}`;

describe('endpoints', () => {
  it('lists exactly the contract routes in routeCatalogue', () => {
    expect(routeCatalogue.map(label).sort()).toEqual([...CONTRACT].sort());
  });

  it('puts every modelled endpoint in the contract or in foundationRoutes, with the same method and path', () => {
    const known = [...routeCatalogue, ...foundationRoutes, ...assistantRoutes, ...retrievalRoutes, ...monitorRoutes, ...hitlRoutes].map(label);
    for (const endpoint of Object.values(endpoints)) {
      expect(known, `${label(endpoint)} is in neither list`).toContain(label(endpoint));
    }
    expect(foundationRoutes.map(label).filter((route) => CONTRACT.includes(route))).toEqual([]);
  });

  it('uses a foundation endpoint only in features/states, live/ and tests', () => {
    const foundation = Object.entries(endpoints)
      .filter(([, endpoint]) => foundationRoutes.some((route) => label(route) === label(endpoint)))
      .map(([name]) => name);
    expect(foundation.length).toBeGreaterThan(0);
    const offenders = Object.entries(sources)
      .filter(([path]) => !/\.test\.tsx?$|^\/src\/(api|features\/states|features\/login|features\/desk|live|test)\//.test(path))
      .filter(([, text]) => foundation.some((name) => new RegExp(`endpoints\\.${name}\\b`).test(text)))
      .map(([path]) => path);
    expect(offenders).toEqual([]);
  });

  it('uses an approvals, coach or correction endpoint only in features/approvals, features/alerts and tests', () => {
    const hitl = Object.entries(endpoints).filter(([, endpoint]) => hitlRoutes.some((route) => label(route) === label(endpoint))).map(([name]) => name);
    expect(hitl).toHaveLength(6);
    const offenders = Object.entries(sources)
      .filter(([path]) => !/\.test\.tsx?$|^\/src\/(api|features\/approvals|features\/alerts|features\/wall)\//.test(path))
      .filter(([, text]) => hitl.some((name) => new RegExp(`endpoints\\.${name}\\b`).test(text)))
      .map(([path]) => path);
    expect(offenders).toEqual([]);
  });

  it('has unique keys and no duplicate routes', () => {
    const keys = Object.values(endpoints).map((endpoint) => endpoint.key);
    expect(new Set(keys).size).toBe(keys.length);
    const routes = [...routeCatalogue, ...foundationRoutes, ...assistantRoutes, ...retrievalRoutes, ...monitorRoutes, ...hitlRoutes].map(label);
    expect(new Set(routes).size).toBe(routes.length);
  });

  it('names every endpoint by its object key, so a query key and an event can find it', () => {
    for (const [name, endpoint] of Object.entries(endpoints)) expect(endpoint.key).toBe(name);
  });
});
