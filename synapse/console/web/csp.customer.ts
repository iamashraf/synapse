/** Must equal the CSP in synapse/customer/app.py (a test compares them). The meta variant omits `frame-ancestors`: only a header can carry it. */
const directives: Readonly<Record<string, string>> = {
  'default-src': "'none'",
  'script-src': "'self'",
  'style-src': "'self'",
  'img-src': "'self'",
  'font-src': "'self'",
  'connect-src': "'self' ws://call.localhost:9980",
  'media-src': "'self' blob:",
  'worker-src': "'none'",
  'frame-src': "'none'",
  'frame-ancestors': "'none'",
  'form-action': "'self'",
  'base-uri': "'none'",
  'object-src': "'none'",
  'require-trusted-types-for': "'script'",
  'trusted-types': "'none'",
};

const TRUSTED_TYPES = ['require-trusted-types-for', 'trusted-types'];

/** Strict unless the mode is exactly 'relaxed' (CUSTOMER_CSP_MODE; anything else fails closed). Relaxed drops only the trusted-types pair. */
const dropFor = (mode: string | undefined): readonly string[] => (mode === 'relaxed' ? TRUSTED_TYPES : []);

const serialise = (skip: ReadonlySet<string>): string =>
  Object.entries(directives)
    .filter(([name]) => !skip.has(name))
    .map(([name, value]) => `${name} ${value}`)
    .join('; ');

export const cspHeader = serialise(new Set());

export const cspMeta = serialise(new Set(['frame-ancestors']));

/** The same for a CUSTOMER_CSP_MODE value: the build (meta tag) and the header file must be built with the gateway's mode. */
export const cspHeaderFor = (mode: string | undefined): string => serialise(new Set(dropFor(mode)));
export const cspMetaFor = (mode: string | undefined): string => serialise(new Set(['frame-ancestors', ...dropFor(mode)]));
