import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { addFixtureLayer, arrayOf, bool, droppedOf, field, isApiError, literal, nullable, num, object, optional, recordOf, request, rowsOf, str, type Endpoint } from '@/api';

const providerSync = object({ provider: str, state: literal('synced', 'pending', 'failed', 'read_only'), code: optional(str), index_version: optional(str) });
/** The trip to the grounding providers (synapse/console/documents_models.py Sync). none: nothing is sent from here. */
const sync = object({ state: literal('synced', 'pending', 'failed', 'read_only', 'none'), providers: arrayOf(providerSync) });
export type ProviderSync = ReturnType<typeof providerSync>;

const item = {
  id: str, title: str, audience: literal('public', 'verified'), effective_date: str, chars: num, sha256: str, status: literal('draft', 'approved', 'withdrawn', 'purged'), purged_at: optional(str), builtin: bool, superseded: optional(bool), tags: arrayOf(str), sync,
};
const detail = { ...item, approved_by: str, sections: num, preview: str, withdrawn_by: nullable(str), withdrawn_at: nullable(str), superseded_by: nullable(str) };
const reconciler = optional(recordOf(literal('ok', 'incomplete', 'unreachable', 'starting')));
const syncLog = optional(literal('ok', 'broken'));
const parseList = object({ documents: rowsOf(object(item)), dropped: field('documents', droppedOf(object(item))), reconciler, sync_log: syncLog });
export type DocList = ReturnType<typeof parseList>;
const parseDetail = object(detail);
const parseUploaded = object({ ...detail, upload_sha256: str, upload_bytes: num });
const parseRejected = object({ rejected: bool });
/** The grounding entries (synapse/console/documents_models.py ProvidersView): each required flag against the provider's live capabilities. */
const providerView = object({ name: str, ground_path: str, store: str, requires: arrayOf(object({ flag: str, state: literal('met', 'unmet', 'unknown') })), health: literal('ok', 'unusable', 'unreachable'), breaker: literal('closed', 'open', 'half_open') });
const parseProviders = object({ providers: arrayOf(providerView), ingest_formats: arrayOf(literal('okf_v2')) });
export type ProviderView = ReturnType<typeof providerView>;
const count = object({ store: str, count: num });
const dryProvider = object({ provider: str, state: str, purge_complete_days: optional(num), artifacts: arrayOf(count), editions: arrayOf(str), caches: arrayOf(count), backup_retention_days: optional(num), error: optional(str) });
export const parseDryRun = object({ id: str, ready: bool, providers: arrayOf(dryProvider), manual: arrayOf(str), host: object({ files: num, answers: num, scrubbed_answers: bool }) });
const purgeProvider = object({ provider: str, state: literal('pending', 'verified', 'complete', 'not_held', 'failed'), code: optional(str), stores: recordOf(literal('hidden', 'erased')), backups_expire_on: optional(str), overdue: optional(bool) });
export const parsePurged = object({ id: str, purged: bool, purge_request_id: str, reason: str, purged_at: str, replayed: bool, providers: arrayOf(purgeProvider), manual: arrayOf(str) });
export type DryRun = ReturnType<typeof parseDryRun>;
export type Purged = ReturnType<typeof parsePurged>;
export const PURGE_REASONS = ['retention', 'erasure', 'legal', 'mistake'] as const;
export type PurgeReason = typeof PURGE_REASONS[number];
export type DocRow = ReturnType<typeof parseList>['documents'][number];
export type DocDetail = ReturnType<typeof parseDetail>;
export type Audience = 'verified' | 'public';
/** The knowledge service's closed tag set (synapse/console/documents_api.py TAGS). */
export const TAGS = ['accounts', 'cards', 'fees', 'international', 'lending', 'mortgages', 'offers', 'payments', 'savings', 'service'] as const;
export type Tag = typeof TAGS[number];

interface UploadBody { readonly filename: string; readonly content_b64: string; readonly audience: Audience; readonly tags: readonly Tag[]; readonly format?: 'okf_v2' }
interface ConfirmBody { readonly confirm: true; readonly confirm_id: string }
interface PurgeBody { readonly reason: PurgeReason; readonly dry_run?: true; readonly confirm?: true; readonly confirm_id?: string; readonly purge_request_id?: string }
interface ApproveBody extends ConfirmBody { readonly supersedes?: string }

const listGet: Endpoint<'/api/documents', never, ReturnType<typeof parseList>> = { key: 'documentsList', method: 'GET', path: '/api/documents', parse: parseList };
const providersGet: Endpoint<'/api/documents/_providers', never, ReturnType<typeof parseProviders>> = { key: 'documentProviders', method: 'GET', path: '/api/documents/_providers', parse: parseProviders };
const detailGet: Endpoint<'/api/documents/{doc_id}', never, DocDetail> = { key: 'documentDetail', method: 'GET', path: '/api/documents/{doc_id}', parse: parseDetail };
const uploadPost: Endpoint<'/api/documents', UploadBody, ReturnType<typeof parseUploaded>> = { key: 'documentUpload', method: 'POST', path: '/api/documents', parse: parseUploaded };
const approvePost: Endpoint<'/api/documents/{doc_id}/approve', ApproveBody, DocDetail> = { key: 'documentApprove', method: 'POST', path: '/api/documents/{doc_id}/approve', parse: parseDetail };
const withdrawPost: Endpoint<'/api/documents/{doc_id}/withdraw', ConfirmBody, DocDetail> = { key: 'documentWithdraw', method: 'POST', path: '/api/documents/{doc_id}/withdraw', parse: parseDetail };
const dryRunPost: Endpoint<'/api/documents/{doc_id}/purge', PurgeBody, DryRun> = { key: 'documentPurgeDryRun', method: 'POST', path: '/api/documents/{doc_id}/purge', parse: parseDryRun };
const purgePost: Endpoint<'/api/documents/{doc_id}/purge', PurgeBody, Purged> = { key: 'documentPurge', method: 'POST', path: '/api/documents/{doc_id}/purge', parse: parsePurged };
const purgeGet: Endpoint<'/api/documents/{doc_id}/purge', never, Purged> = { key: 'documentPurgeStatus', method: 'GET', path: '/api/documents/{doc_id}/purge', parse: parsePurged };
const rejectDelete: Endpoint<'/api/documents/{doc_id}', never, ReturnType<typeof parseRejected>> = { key: 'documentReject', method: 'DELETE', path: '/api/documents/{doc_id}', parse: parseRejected };

if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).documentsLayer(r));

export const useDocumentList = () => useQuery({ queryKey: ['documents', 'list'], queryFn: ({ signal }) => request(listGet, { signal }) });
/** Fails closed: until it loads, and when it fails, no ingest format is on offer. */
export const useProviders = () => useQuery({ queryKey: ['documents', 'providers'], queryFn: ({ signal }) => request(providersGet, { signal }) });
export const useDocument = (id: string) => useQuery({ queryKey: ['documents', 'detail', id], queryFn: ({ signal }) => request(detailGet, { params: { doc_id: id }, signal }) });

const WRITE_TIMEOUT_MS = 50_000;

/** A write that timed out or lost the network may have landed: only a refusal says nothing changed. */
export const outcomeUnknown = (error: unknown) => isApiError(error) && (error.code === 'outcome_unknown' || error.kind === 'timeout' || error.kind === 'network');

/** On a result not known, read the document again: if it already reads `landed`, that is the outcome; otherwise the error stands. */
async function settle<R>(write: Promise<R>, id: string, landed: (d: DocDetail) => boolean): Promise<R | DocDetail> {
  try {
    return await write;
  } catch (error) {
    if (!outcomeUnknown(error)) throw error;
    const now = await request(detailGet, { params: { doc_id: id } }).catch(() => undefined);
    if (now !== undefined && landed(now)) return now;
    throw error;
  }
}

function useChanging<V, R>(fn: (v: V) => Promise<R>) {
  const client = useQueryClient();
  return useMutation({ mutationFn: fn, onSettled: async () => { await client.invalidateQueries({ queryKey: ['documents'] }); } });
}
export const useUpload = () => {
  const client = useQueryClient();
  return useChanging((body: UploadBody) => {
    const id = body.filename.replace(/\.[a-z]+$/, '');
    const before = client.getQueryData<DocList>(['documents', 'list']);
    // A draft under this name is this upload only if the name was not listed before: names are never reused.
    const absent = before?.dropped === 0 && !before.documents.some((r) => r.id === id);
    return settle(request(uploadPost, { body, timeoutMs: WRITE_TIMEOUT_MS }), id, (d) => absent && d.status === 'draft');
  });
};
/** `supersedes` makes the draft a new edition: that approved upload is withdrawn in the same step. */
export const useApprove = () => useChanging(({ id, supersedes }: { id: string; supersedes?: string | undefined }) =>
  settle(request(approvePost, { params: { doc_id: id }, body: { confirm: true, confirm_id: id, ...(supersedes === undefined ? {} : { supersedes }) }, timeoutMs: WRITE_TIMEOUT_MS }),
    id, (d) => d.status === 'approved'));
export const useReject = () => useChanging((id: string) => request(rejectDelete, { params: { doc_id: id } }));
export const useWithdraw = () => useChanging((id: string) =>
  settle(request(withdrawPost, { params: { doc_id: id }, body: { confirm: true, confirm_id: id }, timeoutMs: WRITE_TIMEOUT_MS }), id, (d) => d.status === 'withdrawn'));

/** The dry run changes nothing, so it runs on its own whenever the reason changes. */
export const useDryRun = (id: string, reason: PurgeReason, enabled: boolean) =>
  useQuery({ queryKey: ['documents', 'purge', 'dry', id, reason], enabled, gcTime: 0, retry: false, refetchOnWindowFocus: false,
    queryFn: ({ signal }) => request(dryRunPost, { params: { doc_id: id }, body: { reason, dry_run: true }, signal }) });
/** A new purge request id. The dialog keeps one per confirm, so a retry after a timeout is the same purge to the server, not a second one. */
/** getRandomValues, not randomUUID: the console may be served without a secure context (see desk/queries.ts). */
export const newRequestId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join('');
export const useConfirmPurge = (id: string) => useChanging(({ reason, purge_request_id }: { reason: PurgeReason; purge_request_id: string }) =>
  request(purgePost, { params: { doc_id: id }, body: { reason, confirm: true, confirm_id: id, purge_request_id }, timeoutMs: WRITE_TIMEOUT_MS }));
const REFRESH_MS = 30_000;
const FAILED_REFRESH_MS = 300_000;   // the engine tries a failed row again only hourly
export const isMoving = (p: Purged) => p.providers.some((r) => r.state === 'pending' || r.state === 'verified' || r.state === 'failed');
const refreshMs = (p: Purged) => (p.providers.some((r) => r.state === 'pending' || r.state === 'verified') ? REFRESH_MS : FAILED_REFRESH_MS);
/** A store that is only hidden, a provider still working or a failed row the engine retries moves on its own for days: read again until every provider is complete or has nothing to do. */
export const usePurgeStatus = (id: string, enabled: boolean) =>
  useQuery({ queryKey: ['documents', 'purge', 'status', id], enabled, retry: false, queryFn: ({ signal }) => request(purgeGet, { params: { doc_id: id }, signal }),
    refetchInterval: (q) => (q.state.data !== undefined && isMoving(q.state.data) ? refreshMs(q.state.data) : false) });
