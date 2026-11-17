import { describe, expect, it } from 'vitest';
import { cspHeader, cspHeaderFor, cspMeta, cspMetaFor } from '../csp';

// Deliberate pins: the gateway's hand-written policy (synapse/console/app.py) must match cspHeader.
// Widening the policy fails here until the literals are updated on purpose, and the gateway track is told.
const HEADER =
  "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self' ws://call.localhost:9980; media-src 'self' blob:; worker-src 'none'; frame-src 'none'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'; object-src 'none'; require-trusted-types-for 'script'; trusted-types 'none'";
const META = HEADER.replace(" frame-ancestors 'none';", '');

describe('csp', () => {
  it('pins the exact header', () => {
    expect(cspHeader).toBe(HEADER);
  });
  it('pins the exact meta policy (the header without frame-ancestors)', () => {
    expect(cspMeta).toBe(META);
  });
  it('the mtls overlay differs only in the LiveKit scheme (wss), header and meta', () => {
    const wss = 'wss://call.localhost:9980';
    expect(cspHeaderFor(wss)).toBe(HEADER.replace('ws://call.localhost:9980', wss));
    expect(cspMetaFor(wss)).toBe(META.replace('ws://call.localhost:9980', wss));
    expect(cspHeaderFor(wss)).toContain(`connect-src 'self' ${wss};`);
  });
});
