/** The pure half of the schema form: reading a pydantic JSON schema, and the checks and clean-up around a body. */
export interface Schema {
  readonly $ref?: string; readonly $defs?: Readonly<Record<string, Schema>>;
  readonly type?: string; readonly title?: string; readonly enum?: readonly string[]; readonly const?: string;
  readonly anyOf?: readonly Schema[]; readonly items?: Schema;
  readonly properties?: Readonly<Record<string, Schema>>; readonly additionalProperties?: Schema | boolean;
  readonly required?: readonly string[];
  readonly maxLength?: number; readonly pattern?: string; readonly minimum?: number; readonly maximum?: number;
  readonly minItems?: number; readonly maxItems?: number;
  readonly default?: unknown;
}
export interface Choice { readonly value: string; readonly label?: string; readonly tier?: string; readonly state_changing?: boolean }
export interface FormSpec {
  readonly schema: Schema;
  /** Allowed values by field path, list positions left out ("constraints.action"). */
  readonly choices: Readonly<Record<string, readonly Choice[]>>;
  readonly template: Readonly<Record<string, unknown>>;
}
export interface FieldIssue { readonly code?: string | undefined; readonly path?: string | undefined; readonly message?: string | undefined }

/** Follows $ref, and unwraps "X or null" to X with `optional`. */
export function resolve(node: Schema, root: Schema): { readonly schema: Schema; readonly optional: boolean } {
  if (node.$ref !== undefined) return resolve(root.$defs?.[node.$ref.replace('#/$defs/', '')] ?? {}, root);
  const real = node.anyOf?.filter((s) => s.type !== 'null');
  if (real?.length === 1 && real[0] !== undefined) return { schema: resolve(real[0], root).schema, optional: true };
  return { schema: node, optional: false };
}

/** A new value for a section or a list entry the person just added. */
export function blank(node: Schema, root: Schema): unknown {
  const { schema, optional } = resolve(node, root);
  if (optional) return null;
  if (schema.properties !== undefined) {
    return Object.fromEntries(Object.entries(schema.properties).flatMap(([k, s]) => {
      const v = blank(s, root);
      return v === undefined ? [] : [[k, v]];
    }));
  }
  if (schema.type === 'array') return [];
  if (schema.type === 'string') return schema.enum?.[0] ?? '';
  if (schema.type === 'boolean') return node.default === true;
  if (schema.type === 'object') return {};
  return undefined;
}

/** `a[0].b` and `a.0.b` are the same place. */
export const normalise = (path: string) => path.replace(/\[(\d+)\]/g, '.$1');

/** The body as it is saved: blank lines in a list of phrases and empty tool notes are dropped. */
export function prune(value: unknown, key = ''): Record<string, unknown> {
  const walk = (v: unknown, k: string): unknown => {
    if (Array.isArray(v)) return v.map((x) => walk(x, k)).filter((x) => x !== '');
    if (typeof v !== 'object' || v === null) return v;
    return Object.fromEntries(Object.entries(v).filter(([, x]) => !(k === 'tool_notes' && x === '')).map(([n, x]) => [n, walk(x, n)]));
  };
  return walk(value, key) as Record<string, unknown>;
}
