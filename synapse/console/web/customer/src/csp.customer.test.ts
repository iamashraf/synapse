import { describe, expect, it } from 'vitest';
import appPy from '../../../../customer/app.py?raw';
import { cspHeader, cspMeta } from '../../csp.customer';

/** The CSP string literal in the gateway, with Python's string concatenation joined. */
function gatewayCsp(): string {
  const block = /CSP = \(([\s\S]*?)\)\nHEADERS/.exec(appPy)?.[1] ?? '';
  return [...block.matchAll(/"([^"]*)"/g)].map((m) => m[1]).join('');
}

describe('customer csp', () => {
  it('equals the gateway CSP in synapse/customer/app.py', () => {
    expect(gatewayCsp()).not.toBe('');
    expect(cspHeader).toBe(gatewayCsp());
  });
  it('the meta variant is the header without frame-ancestors', () => {
    expect(cspMeta).toBe(cspHeader.replace(" frame-ancestors 'none';", ''));
    expect(cspMeta).not.toContain('frame-ancestors');
  });
  it('connect-src is self plus the LiveKit signalling socket only, with no staff origin', () => {
    expect(cspHeader).toContain("connect-src 'self' ws://call.localhost:9980;");
    expect(cspHeader).not.toMatch(/localhost:(9980|8900)(?!\s*;)/);
    expect(cspHeader).not.toMatch(/https?:/);
  });
  it('the gateway Permissions-Policy allows the microphone for this origin only', () => {
    expect(appPy).toContain('"Permissions-Policy": "microphone=(self), camera=(), geolocation=()"');
  });
});
