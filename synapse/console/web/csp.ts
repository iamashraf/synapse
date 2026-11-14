/**
 * The Content-Security-Policy for the built console (spec 6.4).
 *
 * The gateway sends this as a response header on every page. The build also
 * injects it as a <meta> tag, so a static file server is covered too. A meta tag
 * cannot carry `frame-ancestors`, so that directive is header-only and is left
 * out of the meta variant. The dev server gets no policy: it injects inline
 * scripts and runs on loopback against fixtures only.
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

const HEADER_ONLY = new Set(['frame-ancestors']);

function serialise(skip: ReadonlySet<string>): string {
  return Object.entries(directives)
    .filter(([name]) => !skip.has(name))
    .map(([name, value]) => `${name} ${value}`)
    .join('; ');
}

/** Value for the `Content-Security-Policy` response header. */
export const cspHeader = serialise(new Set());

/** Value for the `<meta http-equiv>` variant injected at build time. */
export const cspMeta = serialise(HEADER_ONLY);
