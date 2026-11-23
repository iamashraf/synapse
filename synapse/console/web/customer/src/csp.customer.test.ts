import { describe, expect, it } from 'vitest';
import appPy from '../../../../customer/app.py?raw';
import { cspHeader, cspHeaderFor, cspMeta, cspMetaFor } from '../../csp.customer';

/** A Python string literal block in the gateway, with the string concatenation joined. */
function pyStrings(block: RegExp): string {
  return [...(block.exec(appPy)?.[1] ?? '').matchAll(/"([^"]*)"/g)].map((m) => m[1]).join('');
}
/** The gateway's strict CSP: _STRICT plus _TRUSTED_TYPES. */
const gatewayCsp = (): string => pyStrings(/_STRICT = \(([\s\S]*?)\)\n/).replace('{LIVEKIT_WS}', 'ws://call.localhost:9980') + pyStrings(/_TRUSTED_TYPES = (".*")\n/);
const TRUSTED_TYPES = ["require-trusted-types-for 'script'", "trusted-types 'none'"];

describe('customer csp mode (CUSTOMER_CSP_MODE)', () => {
  const strict = cspHeader.split('; ');
  it('strict is the default and keeps every directive, trusted types included', () => {
    expect(cspHeaderFor(undefined)).toBe(cspHeader);
    expect(strict).toHaveLength(15);
    for (const d of TRUSTED_TYPES) expect(strict).toContain(d);
    expect(cspMetaFor(undefined)).toBe(cspMeta);
  });
  it('relaxed differs from strict only by the two trusted-types directives, in header and meta', () => {
    expect(cspHeaderFor('relaxed').split('; ')).toEqual(strict.filter((d) => !TRUSTED_TYPES.includes(d)));
    expect(cspMetaFor('relaxed').split('; ')).toEqual(cspMeta.split('; ').filter((d) => !TRUSTED_TYPES.includes(d)));
  });
  it('an unknown or differently cased mode fails closed to strict', () => {
    for (const m of ['', 'Relaxed', 'RELAXED', ' relaxed', 'off', '0', 'strict ', 'relaxed;']) expect(cspHeaderFor(m)).toBe(cspHeader);
  });
});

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
