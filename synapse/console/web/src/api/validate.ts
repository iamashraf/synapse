/**
 * Runtime shape checks for every response (spec 6.2, 6.4). Small, hand-written, no library.
 * A parser takes `unknown`, returns a typed value or throws ShapeError naming the bad path.
 * The static types in types.ts are inferred from these parsers, so there is one source of truth.
 */

export class ShapeError extends Error {
  constructor(
    readonly path: string,
    readonly expected: string,
  ) {
    super(`${path}: expected ${expected}`);
    this.name = 'ShapeError';
  }
}

export type Parser<T> = (value: unknown, path?: string) => T;
export type Infer<P> = P extends Parser<infer T> ? T : never;

function fail(path: string, expected: string): never {
  throw new ShapeError(path, expected);
}

export const str: Parser<string> = (value, path = '$') =>
  typeof value === 'string' ? value : fail(path, 'string');

export const num: Parser<number> = (value, path = '$') =>
  typeof value === 'number' && Number.isFinite(value) ? value : fail(path, 'number');

export const bool: Parser<boolean> = (value, path = '$') =>
  typeof value === 'boolean' ? value : fail(path, 'boolean');

/** One of a fixed set of strings. */
export function literal<const T extends readonly string[]>(...allowed: T): Parser<T[number]> {
  return (value, path = '$') => {
    const match = allowed.find((candidate) => candidate === value);
    return match ?? fail(path, allowed.map((a) => `"${a}"`).join(' | '));
  };
}

/** The key may be missing or undefined. JSON has no undefined, so null counts as missing too. */
export function optional<T>(inner: Parser<T>): Parser<T | undefined> {
  return (value, path = '$') => (value === undefined || value === null ? undefined : inner(value, path));
}

export function arrayOf<T>(item: Parser<T>): Parser<T[]> {
  return (value, path = '$') => {
    if (!Array.isArray(value)) return fail(path, 'array');
    return (value as unknown[]).map((entry, index) => item(entry, `${path}[${String(index)}]`));
  };
}

/** A parser that reads a different (wire) key than the property it fills: `liveUpdates: field('live_updates', bool)`. */
export type WireParser<T> = Parser<T> & { readonly wireKey: string };
export function field<T>(wireKey: string, inner: Parser<T>): WireParser<T> {
  return Object.assign((value: unknown, path?: string) => inner(value, path), { wireKey });
}

/** Keys whose parser accepts undefined (see `optional`) become optional properties. */
type Shape<S extends Record<string, Parser<unknown>>> = {
  [K in keyof S as undefined extends Infer<S[K]> ? never : K]: Infer<S[K]>;
} & {
  [K in keyof S as undefined extends Infer<S[K]> ? K : never]?: Infer<S[K]>;
};

export function object<S extends Record<string, Parser<unknown>>>(spec: S): Parser<Shape<S>> {
  return (value, path = '$') => {
    if (typeof value !== 'object' || value === null || Array.isArray(value)) return fail(path, 'object');
    const source = value as Record<string, unknown>;
    const result: Record<string, unknown> = {};
    for (const key of Object.keys(spec)) {
      const parse = spec[key];
      const wire = parse && 'wireKey' in parse && typeof parse.wireKey === 'string' ? parse.wireKey : key;
      if (parse) result[key] = parse(source[wire], `${path}.${wire}`);
    }
    return result as Shape<S>;
  };
}

/** For endpoints that return no body worth reading (204). */
export const nothing: Parser<undefined> = () => undefined;
