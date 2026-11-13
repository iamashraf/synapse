import { describe, expect, it } from 'vitest';
import { endpoints, routeCatalogue } from './endpoints';

describe('endpoints', () => {
  it('lists every modelled endpoint in the spec 5.3 catalogue, with the same method and path', () => {
    for (const endpoint of Object.values(endpoints)) {
      expect(
        routeCatalogue.some((route) => route.method === endpoint.method && route.path === endpoint.path),
        `${endpoint.method} ${endpoint.path} is missing from routeCatalogue`,
      ).toBe(true);
    }
  });

  it('has unique keys and no duplicate routes', () => {
    const keys = Object.values(endpoints).map((endpoint) => endpoint.key);
    expect(new Set(keys).size).toBe(keys.length);
    const routes = routeCatalogue.map((route) => `${route.method} ${route.path}`);
    expect(new Set(routes).size).toBe(routes.length);
  });

  it('names every endpoint by its object key, so a query key and an event can find it', () => {
    for (const [name, endpoint] of Object.entries(endpoints)) expect(endpoint.key).toBe(name);
  });
});
