/**
 * The Content-Security-Policy for the built customer page. It must equal the CSP in
 * synapse/customer/app.py (a test compares the two). The gateway sends it as a header on every
 * response. The build also injects it as a <meta> tag, minus `frame-ancestors`, which only a header can carry.
 */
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

/** Value for the `Content-Security-Policy` response header. */
export const cspHeader = serialise(new Set());

/** Value for the `<meta http-equiv>` variant (the header without `frame-ancestors`). */
export const cspMeta = serialise(new Set(['frame-ancestors']));

/** The same for a CUSTOMER_CSP_MODE value: the build (meta tag) and the header file must be built with the gateway's mode. */
export const cspHeaderFor = (mode: string | undefined): string => serialise(new Set(dropFor(mode)));
export const cspMetaFor = (mode: string | undefined): string => serialise(new Set(['frame-ancestors', ...dropFor(mode)]));
