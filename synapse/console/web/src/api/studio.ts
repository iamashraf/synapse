import type { Endpoint } from './endpoints';
import { bool, droppedOf, field, nullable, num, object, rowsOf, str } from './validate';

/** One studio object as GET /api/studio/blocks lists it (synapse/console/studio_api.py). Shared: Workflows, Call flows and Phone numbers read it. */
export const studioSummaryFields = {
  kind: str,
  name: str,
  draftRev: field('draft_rev', nullable(num)),
  latest: nullable(object({ version: str, state: str })),
  test: nullable(object({ version: str, sha256: str })),
  live: nullable(object({ version: str, sha256: str, disabled: bool, regate: bool })),
  gate: nullable(str),
};
const summary = object(studioSummaryFields);
const listOf = object({ items: rowsOf(summary), dropped: field('items', droppedOf(summary)), next: nullable(str) });
const saved = object({ kind: str, name: str, rev: num });
export type StudioSummary = ReturnType<typeof summary>;

/** A studio binding: one line of synapse/flow/lines.py's entrypoints, named by its own `line` (synapse/studio/service.py _binding). */
export interface BindingBody {
  readonly line: string; readonly label: string; readonly number: string | null;
  readonly flow: string; readonly version: string; readonly exposure: 'test_only' | 'public';
}

/** Keys start with "studio", so Workflows' one refresh finds them. Pages hold 25 by default; one fixed larger page. */
export const studioBlocks: Endpoint<'/api/studio/blocks', never, ReturnType<typeof listOf>> =
  { key: 'studioBlocks', method: 'GET', path: '/api/studio/blocks', parse: listOf, search: 'limit=100' };
/** Create (If-None-Match: *) or update (If-Match: "rev") a binding draft. A draft changes nothing live: only the studio gate releases it. */
export const saveBindingDraft: Endpoint<'/api/studio/blocks/binding/{name}/draft', { readonly body: BindingBody }, ReturnType<typeof saved>> =
  { key: 'studioSaveDraft', method: 'PUT', path: '/api/studio/blocks/binding/{name}/draft', parse: saved };
