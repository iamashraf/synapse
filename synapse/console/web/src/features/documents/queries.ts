import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { addFixtureLayer, arrayOf, bool, literal, nullable, num, object, request, str, type Endpoint } from '@/api';

const item = {
  id: str, title: str, audience: literal('public', 'verified'), effective_date: str, chars: num, sha256: str, status: literal('draft', 'approved', 'withdrawn'), builtin: bool,
};
const detail = { ...item, approved_by: str, sections: num, preview: str, withdrawn_by: nullable(str), withdrawn_at: nullable(str) };
const parseList = object({ documents: arrayOf(object(item)) });
const parseDetail = object(detail);
const parseUploaded = object({ ...detail, upload_sha256: str, upload_bytes: num });
const parseRejected = object({ rejected: bool });
export type DocRow = ReturnType<typeof parseList>['documents'][number];
export type DocDetail = ReturnType<typeof parseDetail>;
export type Audience = 'verified' | 'public';

interface UploadBody { readonly filename: string; readonly content_b64: string; readonly audience: Audience }
interface ApproveBody { readonly confirm: true; readonly confirm_id: string }

// Defined here because src/api/endpoints.ts is shared.
const listGet: Endpoint<'/api/documents', never, ReturnType<typeof parseList>> = { key: 'documentsList', method: 'GET', path: '/api/documents', parse: parseList };
const detailGet: Endpoint<'/api/documents/{doc_id}', never, DocDetail> = { key: 'documentDetail', method: 'GET', path: '/api/documents/{doc_id}', parse: parseDetail };
const uploadPost: Endpoint<'/api/documents', UploadBody, ReturnType<typeof parseUploaded>> = { key: 'documentUpload', method: 'POST', path: '/api/documents', parse: parseUploaded };
const approvePost: Endpoint<'/api/documents/{doc_id}/approve', ApproveBody, DocDetail> = { key: 'documentApprove', method: 'POST', path: '/api/documents/{doc_id}/approve', parse: parseDetail };
const withdrawPost: Endpoint<'/api/documents/{doc_id}/withdraw', ApproveBody, DocDetail> = { key: 'documentWithdraw', method: 'POST', path: '/api/documents/{doc_id}/withdraw', parse: parseDetail };
const rejectDelete: Endpoint<'/api/documents/{doc_id}', never, ReturnType<typeof parseRejected>> = { key: 'documentReject', method: 'DELETE', path: '/api/documents/{doc_id}', parse: parseRejected };

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).documentsLayer(r));

export const useDocumentList = () => useQuery({ queryKey: ['documents', 'list'], queryFn: ({ signal }) => request(listGet, { signal }).then((r) => r.documents) });
export const useDocument = (id: string) => useQuery({ queryKey: ['documents', 'detail', id], queryFn: ({ signal }) => request(detailGet, { params: { doc_id: id }, signal }) });

function useChanging<V, R>(fn: (v: V) => Promise<R>) {
  const client = useQueryClient();
  return useMutation({ mutationFn: fn, onSettled: async () => { await client.invalidateQueries({ queryKey: ['documents'] }); } });
}
export const useUpload = () => useChanging((body: UploadBody) => request(uploadPost, { body }));
export const useApprove = () => useChanging((id: string) => request(approvePost, { params: { doc_id: id }, body: { confirm: true, confirm_id: id } }));
export const useReject = () => useChanging((id: string) => request(rejectDelete, { params: { doc_id: id } }));
export const useWithdraw = () => useChanging((id: string) => request(withdrawPost, { params: { doc_id: id }, body: { confirm: true, confirm_id: id } }));
