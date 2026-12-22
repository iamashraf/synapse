import { useState } from 'react';
import { isApiError } from '@/api';
import { useCan } from '@/auth';
import { Banner, Button, DroppedNote, EmptyState, Field, formatDate, href, IdText, Input, PageHeader, Panel, Segmented, SkeletonRows, Table, UntrustedText, useRouter, type Column } from '@/ui';
import { messages as m } from './messages';
import { AudiencePill, StatusPill, SyncPill } from './pills';
import { Problem } from './Problem';
import { outcomeUnknown, TAGS, useDocumentList, useUpload, type Audience, type DocRow, type Tag } from './queries';
import './documents.css';

export const MAX_BYTES = 2_000_000;
export const NAME = /^[a-z][a-z0-9-]{0,40}\.(pdf|docx|md|txt)$/;

/** A reason a file cannot be uploaded, found in the browser before anything is sent. The server checks the same rules again. */
export function precheck(file: Pick<File, 'name' | 'size'>): string | null {
  if (!NAME.test(file.name)) return m.upload.pre.name;
  if (file.size === 0) return m.upload.pre.empty;
  return file.size > MAX_BYTES ? m.upload.pre.size : null;
}

const readBase64 = (file: File): Promise<string> => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => { resolve(typeof reader.result === 'string' ? (reader.result.split(',', 2)[1] ?? '') : ''); };
  reader.onerror = () => { reject(new Error('read failed')); };
  reader.readAsDataURL(file);
});

const size = (chars: number) => `${chars.toLocaleString('en-GB')} chars`;
const columns: readonly Column<DocRow>[] = [
  { id: 'name', header: m.list.columns.name, cell: (r) => <span className="mono dc-name trunc" title={r.id}>{r.id}</span> },
  { id: 'title', header: m.list.columns.title, cell: (r) => <span className="tbl-prose"><UntrustedText text={r.title} /></span> },
  { id: 'audience', header: m.list.columns.audience, cell: (r) => <AudiencePill audience={r.audience} /> },
  { id: 'topics', header: m.list.columns.topics, cell: (r) => <Topics tags={r.tags} /> },
  { id: 'status', header: m.list.columns.status, cell: (r) => <StatusPill status={r.status} /> },
  { id: 'sync', header: m.list.columns.sync, cell: (r) => <SyncPill state={r.sync.state} status={r.status} builtin={r.builtin} /> },
  { id: 'size', header: m.list.columns.size, cell: (r) => <span className="mono">{size(r.chars)}</span> },
  { id: 'date', header: m.list.columns.date, cell: (r) => <span className="mono">{formatDate(r.effective_date, { timeZone: 'UTC' })}</span> },
];

/** Tags as words; an unknown one (a newer service) shows as sent, as inert text. */
export function Topics({ tags }: { readonly tags: readonly string[] }) {
  return tags.length === 0 ? <span className="muted">{m.noTopics}</span> : <span className="tbl-prose">{tags.map((t) => (m.tags as Record<string, string>)[t] ?? t).join(', ')}</span>;
}

function Upload() {
  const upload = useUpload();
  const [file, setFile] = useState<File | null>(null);
  const [audience, setAudience] = useState<Audience>('verified');
  const [tags, setTags] = useState<readonly Tag[]>(() => TAGS.filter((t) => t === new URLSearchParams(window.location.search).get('tag')));
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [key, setKey] = useState(0);
  const err = upload.error;
  const submit = async () => {
    if (file === null) { setProblem(m.upload.pickFirst); return; }
    const bad = precheck(file);
    setProblem(bad);
    setDone(null);
    if (bad !== null) return;
    try {
      const body = { filename: file.name, content_b64: await readBase64(file), audience, tags };
      const r = await upload.mutateAsync(body);
      setDone(r.id);
      setFile(null);
      setTags([]);
      setKey((k) => k + 1);
    } catch { /* shown below from upload.error */ }
  };
  return (
    <Panel title={m.upload.title} headingLevel={2}>
      <form className="dc-form" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <Field label={m.upload.file} hint={m.upload.fileHint} {...(problem === null ? {} : { error: problem })}>
          {(f) => <Input {...f} key={key} type="file" accept=".pdf,.docx,.md,.txt" onChange={(e) => { setFile(e.target.files?.[0] ?? null); setProblem(null); setDone(null); upload.reset(); }} />}
        </Field>
        <span className="dc-label" aria-hidden="true">{m.upload.audience}</span>
        <Segmented label={m.upload.audience} value={audience} options={(['verified', 'public'] as const).map((a) => ({ value: a, label: m.upload.audiences[a] }))} onChange={setAudience} />
        <fieldset className="dc-topics" aria-describedby="dc-topics-hint">
          <legend>{m.upload.topics}</legend>
          <p id="dc-topics-hint" className="sm muted">{m.upload.topicsHint}</p>
          <div className="dc-topic-list">
            {TAGS.map((t) => (
              <label key={t} className="dc-topic">
                <input type="checkbox" checked={tags.includes(t)} onChange={(e) => { setTags(e.target.checked ? [...tags, t] : tags.filter((x) => x !== t)); }} /> {m.tags[t]}
              </label>
            ))}
          </div>
        </fieldset>
        <div><Button type="submit" variant="primary" loading={upload.isPending}>{upload.isPending ? m.upload.busy : m.upload.submit}</Button></div>
      </form>
      <div aria-live="polite">
        {done !== null && <Banner tone="verified" title={m.upload.doneTitle}>{m.upload.done(done)}</Banner>}
        {err !== null && (
          <Banner tone="danger" title={outcomeUnknown(err) ? m.detail.unknownTitle : m.upload.refusedTitle}>
            {isApiError(err) && err.serverMessage !== undefined ? <UntrustedText text={err.serverMessage} srLabel="Server message: " /> : outcomeUnknown(err) ? m.detail.unknownBody : m.upload.notIt}
            {isApiError(err) && err.ref !== undefined && <> <IdText value={err.ref} label="reference" copy /></>}
          </Banner>
        )}
      </div>
    </Panel>
  );
}

/** A provider the reconciler cannot see whole, or at all: drift there is not being repaired, so it is said where the list is read. */
function SyncProblems({ found, logBroken }: { readonly found: Readonly<Record<string, string>> | undefined; readonly logBroken: boolean }) {
  const named = (state: 'incomplete' | 'unreachable') => Object.entries(found ?? {}).filter(([, s]) => s === state).map(([n]) => n).join(', ');
  return (
    <>
      {logBroken && <Banner tone="danger" title={m.syncLogBroken.title}>{m.syncLogBroken.body}</Banner>}
      {(['incomplete', 'unreachable'] as const).map((state) => named(state) !== '' && (
        <Banner key={state} tone="warning" title={m.reconciler[state].title}>{m.reconciler[state].body(named(state))}</Banner>
      ))}
    </>
  );
}

export default function DocumentsListScreen() {
  const { navigate } = useRouter();
  const can = useCan();
  const query = useDocumentList();
  const rows = query.data?.documents;
  const upload = can('document.approve') && <Upload />;
  // An "add a document for this topic" link arrives with ?tag=: then the form is what the reader came for.
  const fromTag = new URLSearchParams(window.location.search).has('tag');
  return (
    <div className="dc">
      <PageHeader title={m.list.title}>{m.list.note}</PageHeader>
      {fromTag && upload}
      <div className="row dc-bar">{rows && <span className="sm">{m.list.count(rows.length)}</span>}</div>
      <SyncProblems found={query.data?.reconciler} logBroken={query.data?.sync_log === 'broken'} />
      {query.isError && <Problem error={query.error} onRetry={() => { void query.refetch(); }} />}
      {rows ? (
        <div className="dc-scroll">
          <Table
            label={m.list.tableLabel}
            columns={columns}
            rows={rows}
            getRowId={(r) => r.id}
            onActivate={(r) => { navigate(href('/knowledge/documents/:doc', { doc: r.id })); }}
            empty={<EmptyState title={m.list.empty.title}>{m.list.empty.body}</EmptyState>}
          />
          <DroppedNote count={query.data?.dropped} />
        </div>
      ) : query.isError ? null : <SkeletonRows label={m.list.loading} />}
      {!fromTag && upload}
    </div>
  );
}
