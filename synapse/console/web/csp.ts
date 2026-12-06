/** The Content-Security-Policy for the built console. `frame-ancestors` is header-only, so the meta variant omits it. */
/** The signalling URL the server gives the desk (callstate LIVEKIT_WS_URL): ws on plain compose, wss on the mtls overlay. */
export const DEFAULT_LIVEKIT_WS = 'ws://call.localhost:9980';

const directives = (livekitWs: string): Readonly<Record<string, string>> => ({
  'default-src': "'none'",
  'script-src': "'self'",
  'style-src': "'self'",
  'img-src': "'self'",
  'font-src': "'self'",
  'connect-src': `'self' ${livekitWs}`,
  'media-src': "'self' blob:",
  'worker-src': "'none'",
  'frame-src': "'none'",
  'frame-ancestors': "'none'",
  'form-action': "'self'",
  'base-uri': "'none'",
  'object-src': "'none'",
  'require-trusted-types-for': "'script'",
  'trusted-types': "'none'",
});

const HEADER_ONLY = new Set(['frame-ancestors']);

function serialise(skip: ReadonlySet<string>, livekitWs: string): string {
  return Object.entries(directives(livekitWs))
    .filter(([name]) => !skip.has(name))
    .map(([name, value]) => `${name} ${value}`)
    .join('; ');
}

export const cspHeaderFor = (livekitWs: string): string => serialise(new Set(), livekitWs);
export const cspHeader = cspHeaderFor(DEFAULT_LIVEKIT_WS);

export const cspMetaFor = (livekitWs: string): string => serialise(HEADER_ONLY, livekitWs);
export const cspMeta = cspMetaFor(DEFAULT_LIVEKIT_WS);
