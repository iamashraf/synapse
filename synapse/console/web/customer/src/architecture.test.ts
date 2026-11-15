/** Guards that keep the customer page separate from the staff console and keep secrets away from logs and storage. */
import { describe, expect, it } from 'vitest';
import indexHtml from '../index.html?raw';

const customer = import.meta.glob<string>('/customer/src/**/*.{ts,tsx,css}', { query: '?raw', import: 'default', eager: true });
const staff = import.meta.glob<string>('/src/**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true });

const isTest = (path: string) => /\.test\.tsx?$/.test(path) || path.includes('/src/test/');
const code = Object.entries(customer).filter(([p]) => /\.tsx?$/.test(p) && !isTest(p));

function importsOf(source: string): string[] {
  return [...source.matchAll(/(?:from|import)\s*\(?\s*['"]([^'"]+)['"]/g)].flatMap((m) => (m[1] ? [m[1]] : []));
}

/** Resolves a relative specifier from a file path to a path without the leading slash. */
function resolve(from: string, spec: string): string {
  const parts = from.replace(/^\//, '').split('/').slice(0, -1);
  for (const part of spec.split('/')) {
    if (part === '..') parts.pop();
    else if (part !== '.') parts.push(part);
  }
  return parts.join('/');
}

/** `/customer/src/features/chat/x.tsx` is `features/chat`; `/customer/src/ui/x.tsx` is `ui`; top-level files are `root`. */
function layerOf(path: string): string {
  const [first, second] = path.replace('/customer/src/', '').split('/');
  if (first === 'features') return `features/${second ?? ''}`;
  return first?.includes('.') ? 'root' : (first ?? 'root');
}

const ALLOWED: Record<string, readonly string[]> = {
  ui: ['ui', 'messages', 'transport'], // transport types only
  transport: ['transport', 'messages'],
  state: ['state', 'transport', 'messages'],
};

describe('separation from the staff console', () => {
  it('has customer files to scan', () => {
    expect(code.length).toBeGreaterThan(5);
    expect(Object.keys(staff).length).toBeGreaterThan(5);
  });
  it('customer code imports nothing from src/ or @/', () => {
    const bad = code.flatMap(([path, source]) =>
      importsOf(source).filter((s) => s.startsWith('@/') || (s.startsWith('.') && resolve(path, s).startsWith('src/'))).map((s) => `${path}: ${s}`),
    );
    expect(bad).toEqual([]);
  });
  it('src/ imports nothing from customer/', () => {
    const bad = Object.entries(staff).flatMap(([path, source]) =>
      isTest(path) ? [] : importsOf(source).filter((s) => /(^|\/)customer(\/|$)/.test(s)).map((s) => `${path}: ${s}`),
    );
    expect(bad).toEqual([]);
  });
});

describe('layering', () => {
  it('ui, transport and state stay in their lanes; features never import each other', () => {
    const bad = code.flatMap(([path, source]) => {
      const layer = layerOf(path);
      const allowed = ALLOWED[layer] ?? (layer.startsWith('features/') ? ['ui', 'state', 'transport', 'messages', layer] : undefined);
      if (!allowed) return [];
      return importsOf(source)
        .filter((s) => s.startsWith('.'))
        .flatMap((s) => {
          const target = resolve(path, s).replace(/^customer\/src\//, '');
          const targetLayer = layerOf(`/customer/src/${target}`);
          const name = targetLayer === 'root' ? target.replace(/\.\w+$/, '') : targetLayer;
          return allowed.includes(name) ? [] : [`${path} -> ${s}`];
        });
    });
    expect(bad).toEqual([]);
  });
});

describe('network and secrets', () => {
  const outside = (dir: string) => code.filter(([p]) => !p.startsWith(dir));
  it('fetch, EventSource and WebSocket appear only under transport/', () => {
    const bad = outside('/customer/src/transport/').filter(([, s]) => /\b(fetch|EventSource|WebSocket|XMLHttpRequest)\b/.test(s)).map(([p]) => p);
    expect(bad).toEqual([]);
  });
  it('livekit-client is imported only by transport/livekit.ts', () => {
    const bad = code.filter(([p, s]) => p !== '/customer/src/transport/livekit.ts' && s.includes('livekit-client')).map(([p]) => p);
    expect(bad).toEqual([]);
  });
  it.each([
    ['dangerouslySetInnerHTML', /dangerouslySetInnerHTML/],
    ['eval', /\beval\s*\(/],
    ['localStorage', /localStorage/],
    ['sessionStorage', /sessionStorage/],
    ['indexedDB', /indexedDB/],
    ['document.cookie', /document\.cookie/],
    ['console.', /\bconsole\./],
  ])('no %s anywhere in customer/src', (_name, pattern) => {
    expect(code.filter(([, s]) => pattern.test(s)).map(([p]) => p)).toEqual([]);
  });
});

describe('page shell', () => {
  it('index.html has no inline style or inline script', () => {
    expect(indexHtml).not.toMatch(/\sstyle\s*=/i);
    expect(indexHtml).not.toMatch(/<script(?![^>]*\ssrc=)[^>]*>/i);
  });
  it('no inline style attribute in any component', () => {
    expect(code.filter(([, s]) => /\bstyle=\{|\bstyle="/.test(s)).map(([p]) => p)).toEqual([]);
  });
  it('every var(--token) used in the CSS is defined in tokens.css', () => {
    const tokens = customer['/customer/src/styles/tokens.css'] ?? '';
    const defined = new Set([...tokens.matchAll(/(--[\w-]+)\s*:/g)].map((m) => m[1]));
    const used = Object.entries(customer)
      .filter(([p]) => p.endsWith('.css'))
      .flatMap(([, s]) => [...s.matchAll(/var\((--[\w-]+)/g)].map((m) => m[1]));
    expect(defined.size).toBeGreaterThan(20);
    expect(used.filter((u) => !defined.has(u))).toEqual([]);
  });
});
