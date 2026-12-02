/**
 * Rules that keep the console extensible (spec 6.2 and 6.4). They scan the source, so a feature
 * author who breaks one finds out from `npm test`, with the file named.
 */
import { describe, expect, it } from 'vitest';
import indexHtml from '../index.html?raw';
import { cspHeader, cspMeta } from '../csp';

const sources = import.meta.glob<string>('/src/**/*.{ts,tsx,css}', { query: '?raw', import: 'default', eager: true });

const isTest = (path: string) => /\.test\.tsx?$/.test(path);
const appSources = Object.entries(sources).filter(([path]) => !isTest(path) && !path.includes('/src/test/'));

// ---------------------------------------------------------------- layering

/** `/src/features/desk/x.tsx` is layer `features/desk`. `/src/ui/x.tsx` is `ui`. */
export function layerOf(path: string): string {
  const [first, second] = path.replace(/^\/?src\//, '').split('/');
  if (first === 'features' || first === 'admin') return `${first}/${second ?? ''}`;
  return first?.includes('.') ? 'root' : (first ?? 'root');
}

/** Turns an import specifier into a src-relative path, or undefined for a package. */
export function resolveImport(fromPath: string, specifier: string): string | undefined {
  if (specifier.startsWith('@/')) return `src/${specifier.slice(2)}`;
  if (!specifier.startsWith('.')) return undefined;
  const parts = fromPath.replace(/^\//, '').split('/').slice(0, -1);
  for (const part of specifier.split('/')) {
    if (part === '..') parts.pop();
    else if (part !== '.') parts.push(part);
  }
  return parts.join('/');
}

function importsOf(source: string): string[] {
  const found: string[] = [];
  for (const match of source.matchAll(/(?:\bfrom\s+|\bimport\s*\(?\s*)['"]([^'"]+)['"]/g)) {
    if (match[1]) found.push(match[1]);
  }
  return found;
}

const SHARED = ['ui', 'api', 'live', 'auth'];

/** What each layer may import. Features and admin pages never import each other. */
export function allowedLayers(layer: string): readonly string[] | 'any' {
  if (layer.startsWith('features/') || layer.startsWith('admin/')) return [...SHARED, layer];
  switch (layer) {
    case 'ui':
      return ['ui'];
    case 'api':
      return ['api'];
    case 'auth':
      return ['auth', 'api', 'ui'];
    case 'live':
      return ['live', 'api', 'ui', 'auth'];
    case 'styles':
      return ['styles'];
    default:
      return 'any'; // app, root, test
  }
}

/** The one cross-feature door: the builder workspace uses the flow editor, through its index only. */
const isEditorDoor = (own: string, target: string) => own === 'features/builder' && ['src/features/flows/editor', 'src/features/flows/editor/index'].includes(target);

export function layerViolations(path: string, source: string): string[] {
  const own = layerOf(path);
  const allowed = allowedLayers(own);
  if (allowed === 'any') return [];
  const extra = isTest(path) ? ['test'] : [];
  const problems: string[] = [];
  for (const specifier of importsOf(source)) {
    const target = resolveImport(path, specifier);
    if (target === undefined) continue;
    const layer = layerOf(target);
    if (layer === own || allowed.includes(layer) || extra.includes(layer) || isEditorDoor(own, target)) continue;
    problems.push(`${path} (${own}) imports ${specifier} (${layer})`);
  }
  return problems;
}

describe('layering (spec 6.2)', () => {
  it('has no layer importing a layer it must not', () => {
    const problems = Object.entries(sources).flatMap(([path, source]) => layerViolations(path, source));
    expect(problems).toEqual([]);
  });

  describe('the checker itself', () => {
    it('reads imports, dynamic imports and side-effect imports, and not a string that merely says from', () => {
      expect(importsOf("import a from '@/ui'; const x = import('@/api'); import './x.css'; const k = get('from'); const t = `a ${'from'}`;")).toEqual(['@/ui', '@/api', './x.css']);
    });
    it('stops one feature importing another, by alias or by relative path', () => {
      expect(layerViolations('/src/features/desk/Screen.tsx', "import { x } from '@/features/wall/thing';")).toHaveLength(1);
      expect(layerViolations('/src/features/desk/Screen.tsx', "import { x } from '../wall/thing';")).toHaveLength(1);
    });

    it('lets the builder import the flow editor through its index, and nothing deeper', () => {
      expect(layerViolations('/src/features/builder/workspace/W.tsx', "import { x } from '@/features/flows/editor';")).toEqual([]);
      expect(layerViolations('/src/features/builder/workspace/W.tsx', "import { x } from '@/features/flows/editor/state';")).toHaveLength(1);
      expect(layerViolations('/src/features/desk/W.tsx', "import { x } from '@/features/flows/editor';")).toHaveLength(1);
    });
    it('lets a feature import ui, api, live, auth and itself', () => {
      const source = "import a from '@/ui'; import b from '@/api'; import c from '@/live'; import d from '@/auth'; import e from './components/X';";
      expect(layerViolations('/src/features/desk/Screen.tsx', source)).toEqual([]);
    });

    it('stops ui importing a feature, api, auth or app', () => {
      for (const target of ['@/features/desk/X', '@/api', '@/auth', '@/app/App']) {
        expect(layerViolations('/src/ui/Thing.tsx', `import x from '${target}';`), target).toHaveLength(1);
      }
    });

    it('stops a feature importing app, and sees dynamic imports', () => {
      expect(layerViolations('/src/features/desk/S.tsx', "import x from '@/app/App';")).toHaveLength(1);
      expect(layerViolations('/src/features/desk/S.tsx', "const x = lazy(() => import('@/features/wall/Screen'));")).toHaveLength(1);
    });
  });
});

// ---------------------------------------------------------------- browser security (spec 6.4)

function filesContaining(pattern: RegExp, files = appSources): string[] {
  return files.filter(([, source]) => pattern.test(source)).map(([path]) => path);
}

describe('security in the browser (spec 6.4)', () => {
  it('has no raw HTML sink anywhere in the source', () => {
    const sinks = /dangerouslySetInnerHTML|\.innerHTML|\.outerHTML|insertAdjacentHTML|document\.write|createContextualFragment/;
    expect(filesContaining(sinks)).toEqual([]);
  });

  it('has no eval or Function constructor', () => {
    expect(filesContaining(/\beval\s*\(|new Function\s*\(/)).toEqual([]);
  });

  it('keeps localStorage to the theme, recent usernames and per-user flow layouts and nothing else in storage', () => {
    // The second file holds usernames only, never a password or token (owner decision 2026-11-14). The third holds step positions only (owner decision 2026-11-23).
    expect(filesContaining(/localStorage/)).toEqual(['/src/app/theme.tsx', '/src/auth/recentUsernames.ts', '/src/features/flows/editor/layoutStore.ts']);
    expect(filesContaining(/sessionStorage|indexedDB|document\.cookie/)).toEqual([]);
  });

  it('opens external links only through ExternalLink, which sets rel', () => {
    expect(filesContaining(/target\s*=\s*["'{]+_blank/)).toEqual(['/src/ui/ExternalLink.tsx']);
    const link = sources['/src/ui/ExternalLink.tsx'];
    expect(link).toContain('rel="noopener noreferrer"');
  });

  it('has an index.html with no inline script, inline style or event handler attribute', () => {
    expect(indexHtml).not.toMatch(/<script(?![^>]*\ssrc=)[^>]*>/i);
    expect(indexHtml).not.toMatch(/<style/i);
    expect(indexHtml).not.toMatch(/\sstyle\s*=/i);
    expect(indexHtml).not.toMatch(/\son\w+\s*=/i);
  });

  it('has a CSP with no unsafe directive, and the meta form leaves out frame-ancestors', () => {
    for (const policy of [cspHeader, cspMeta]) {
      expect(policy).toContain("default-src 'none'");
      expect(policy).toContain("script-src 'self'");
      expect(policy).toContain("style-src 'self'");
      expect(policy).toContain("require-trusted-types-for 'script'");
      expect(policy).not.toMatch(/unsafe-|\*|data:/);
    }
    expect(cspHeader).toContain("frame-ancestors 'none'");
    expect(cspMeta).not.toContain('frame-ancestors');
  });

  it('names the caller endpoint paths only in callerEndpoints.ts', () => {
    expect(filesContaining(/['"`]\/api\/sim\/calls\b/).filter((p) => p.includes('/features/simulator/'))).toEqual(['/src/features/simulator/callerEndpoints.ts']);
  });

  it('renders caller and model text only through UntrustedText (it is the only <span class="untrusted">)', () => {
    expect(filesContaining(/className="untrusted"/)).toEqual(['/src/ui/UntrustedText.tsx']);
  });
});

// ---------------------------------------------------------------- the dependency list

const isXyflow = (specifier: string) => specifier === '@xyflow/react' || specifier.startsWith('@xyflow/react/');
const isCanvasFile = (path: string) => path.startsWith('/src/features/flows/canvas/');
/** Base UI (ADR 0084): headless popups behind our own ui/ wrappers, styled only by tokens.css. */
const isBaseUi = (specifier: string) => specifier.startsWith('@base-ui/react/');
const isUiFile = (path: string) => path.startsWith('/src/ui/');

/** The console files that may import livekit-client (the customer page has its own). */
const LIVEKIT_FILES = ['/src/features/desk/transport/livekit.ts', '/src/features/monitor/transport.ts', '/src/features/simulator/livekit.ts'];

describe('the dependency list (ADR 0084 widened it for @base-ui/react in ui/ only)', () => {
  it('imports only react, react-dom, TanStack Query, Base UI in ui/ and the app itself at run time', () => {
    const allowed = new Set(['react', 'react-dom', 'react-dom/client', 'react/jsx-runtime', '@tanstack/react-query']);
    const external = appSources
      .filter(([path]) => !path.endsWith('.css'))
      .flatMap(([path, source]) =>
        importsOf(source)
          .filter((s) => !s.startsWith('.') && !s.startsWith('@/') && !allowed.has(s) && !(isCanvasFile(path) && isXyflow(s)) && !(isUiFile(path) && isBaseUi(s)) && !(LIVEKIT_FILES.includes(path) && s === 'livekit-client'))
          .map((s) => `${path}: ${s}`),
      );
    expect(external).toEqual([]);
  });

  it('lets only the desk, monitor and simulator transport files import livekit-client', () => {
    const outside = Object.entries(sources).filter(([path, source]) => !LIVEKIT_FILES.includes(path) && importsOf(source).includes('livekit-client')).map(([path]) => path);
    expect(outside.filter((path) => path !== '/src/architecture.test.ts')).toEqual([]);
  });

  it('lets only the flow canvas folder import @xyflow/react, code or CSS', () => {
    const outside = Object.entries(sources)
      .filter(([path, source]) => !isCanvasFile(path) && importsOf(source).some(isXyflow))
      .map(([path]) => path);
    expect(outside.filter((path) => path !== '/src/architecture.test.ts')).toEqual([]);
    expect(importsOf("import { x } from '@xyflow/react'; import '@xyflow/react/dist/style.css';").every(isXyflow)).toBe(true);
    expect(Object.entries(sources).some(([path, source]) => isCanvasFile(path) && importsOf(source).some(isXyflow))).toBe(true);
  });

  it('lets only ui/ import @base-ui/react, by subpath (never the barrel), so features keep our wrappers', () => {
    const outside = Object.entries(sources)
      .filter(([path, source]) => !isUiFile(path) && importsOf(source).some((s) => s === '@base-ui/react' || isBaseUi(s)))
      .map(([path]) => path);
    expect(outside.filter((path) => path !== '/src/architecture.test.ts')).toEqual([]);
    expect(appSources.filter(([, source]) => importsOf(source).includes('@base-ui/react')).map(([path]) => path)).toEqual([]);
  });
});
