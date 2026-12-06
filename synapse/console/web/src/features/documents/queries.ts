import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { addFixtureLayer, arrayOf, bool, droppedOf, field, isApiError, literal, nullable, num, object, request, rowsOf, str, type Endpoint } from '@/api';

const item = {
  id: str, title: str, audience: literal('public', 'verified'), effective_date: str, chars: num, sha256: str, status: literal('draft', 'approved', 'withdrawn'), builtin: bool, tags: arrayOf(str),
};
const detail = { ...item, approved_by: str, sections: num, preview: str, withdrawn_by: nullable(str), withdrawn_at: nullable(str), superseded_by: nullable(str) };
const parseList = object({ documents: rowsOf(object(item)), dropped: field('documents', droppedOf(object(item))) });
export type DocList = ReturnType<typeof parseList>;
const parseDetail = object(detail);
const parseUploaded = object({ ...detail, upload_sha256: str, upload_bytes: num });
const parseRejected = object({ rejected: bool });
export type DocRow = ReturnType<typeof parseList>['documents'][number];
export type DocDetail = ReturnType<typeof parseDetail>;
export type Audience = 'verified' | 'public';
/** The knowledge service's closed tag set (synapse/console/documents_api.py TAGS). */
export const TAGS = ['accounts', 'cards', 'fees', 'international', 'lending', 'mortgages', 'offers', 'payments', 'savings', 'service'] as const;
export type Tag = typeof TAGS[number];

interface UploadBody { readonly filename: string; readonly content_b64: string; readonly audience: Audience; readonly tags: readonly Tag[] }
interface ConfirmBody { readonly confirm: true; readonly confirm_id: string }
interface ApproveBody extends ConfirmBody { readonly supersedes?: string }

// Defined here because src/api/endpoints.ts is shared.
const listGet: Endpoint<'/api/documents', never, ReturnType<typeof parseList>> = { key: 'documentsList', method: 'GET', path: '/api/documents', parse: parseList };
const detailGet: Endpoint<'/api/documents/{doc_id}', never, DocDetail> = { key: 'documentDetail', method: 'GET', path: '/api/documents/{doc_id}', parse: parseDetail };
const uploadPost: Endpoint<'/api/documents', UploadBody, ReturnType<typeof parseUploaded>> = { key: 'documentUpload', method: 'POST', path: '/api/documents', parse: parseUploaded };
const approvePost: Endpoint<'/api/documents/{doc_id}/approve', ApproveBody, DocDetail> = { key: 'documentApprove', method: 'POST', path: '/api/documents/{doc_id}/approve', parse: parseDetail };
const withdrawPost: Endpoint<'/api/documents/{doc_id}/withdraw', ConfirmBody, DocDetail> = { key: 'documentWithdraw', method: 'POST', path: '/api/documents/{doc_id}/withdraw', parse: parseDetail };
const rejectDelete: Endpoint<'/api/documents/{doc_id}', never, ReturnType<typeof parseRejected>> = { key: 'documentReject', method: 'DELETE', path: '/api/documents/{doc_id}', parse: parseRejected };

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).documentsLayer(r));

export const useDocumentList = () => useQuery({ queryKey: ['documents', 'list'], queryFn: ({ signal }) => request(listGet, { signal }) });
export const useDocument = (id: string) => useQuery({ queryKey: ['documents', 'detail', id], queryFn: ({ signal }) => request(detailGet, { params: { doc_id: id }, signal }) });

// Above the console's 45 s wait on the knowledge service (synapse/console/__main__.py), so the server's own answer comes first.
const WRITE_TIMEOUT_MS = 50_000;

/** A write that timed out or lost the network may have landed: only a refusal says nothing changed. */
export const outcomeUnknown = (error: unknown) => isApiError(error) && (error.code === 'outcome_unknown' || error.kind === 'timeout' || error.kind === 'network');

/** On a result not known, read the document again: if it already reads `landed`, that is the outcome; otherwise the error stands. */
async function settle<R>(write: Promise<R>, id: string, landed: (d: DocDetail) => boolean): Promise<R | DocDetail> {
  try {
    return await write;
  } catch (error) {
    if (!outcomeUnknown(error)) throw error;
    const now = await request(detailGet, { params: { doc_id: id } }).catch(() => undefined); // a failed re-read leaves the outcome unknown, so the first error stands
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
    const absent = before?.dropped === 0 && !before.documents.some((r) => r.id === id);  // an unreadable row may be that name
    return settle(request(uploadPost, { body, timeoutMs: WRITE_TIMEOUT_MS }), id, (d) => absent && d.status === 'draft');
  });
};
/** `supersedes` makes the draft a new edition: that approved upload is withdrawn in the same step. */
export const useApprove = () => useChanging(({ id, supersedes }: { id: string; supersedes?: string | undefined }) =>
  settle(request(approvePost, { params: { doc_id: id }, body: { confirm: true, confirm_id: id, ...(supersedes === undefined ? {} : { supersedes }) }, timeoutMs: WRITE_TIMEOUT_MS }),
    id, (d) => d.status === 'approved'));   // the draft is found first until the rebuild is done, so approved means done
export const useReject = () => useChanging((id: string) => request(rejectDelete, { params: { doc_id: id } }));
export const useWithdraw = () => useChanging((id: string) =>
  settle(request(withdrawPost, { params: { doc_id: id }, body: { confirm: true, confirm_id: id }, timeoutMs: WRITE_TIMEOUT_MS }), id, (d) => d.status === 'withdrawn'));
