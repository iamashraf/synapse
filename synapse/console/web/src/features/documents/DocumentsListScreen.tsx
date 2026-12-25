import { useEffect, useRef, useState } from 'react';
import { isApiError } from '@/api';
import { useCan } from '@/auth';
import { Banner, Button, DroppedNote, EmptyState, Field, formatDate, href, IdText, Input, PageHeader, Panel, Pill, Segmented, SearchExpand, SkeletonHandoff, SkeletonRows, Table, UntrustedText, useMediaQuery, useRouter, type Column } from '@/ui';
import { messages as m } from './messages';
import { AudiencePill, StatusPill, SyncPill } from './pills';
import { Problem } from './Problem';
import { outcomeUnknown, TAGS, useDocumentList, useProviders, useUpload, type Audience, type DocRow, type ProviderView, type Tag } from './queries';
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
  { id: 'status', header: m.list.columns.status, cell: (r) => <StatusPill status={r.status} purgedAt={r.purged_at} superseded={r.superseded === true} /> },
  { id: 'sync', header: m.list.columns.sync, cell: (r) => <SyncPill state={r.sync.state} status={r.status} builtin={r.builtin} superseded={r.superseded === true} /> },
  { id: 'size', header: m.list.columns.size, cell: (r) => <span className="mono">{size(r.chars)}</span> },
  { id: 'date', header: m.list.columns.date, cell: (r) => <span className="mono">{formatDate(r.effective_date, { timeZone: 'UTC' })}</span> },
];

/** Tags as words; an unknown one (a newer service) shows as sent, as inert text. */
export function Topics({ tags }: { readonly tags: readonly string[] }) {
  return tags.length === 0 ? <span className="muted">{m.noTopics}</span> : <span className="tbl-prose">{tags.map((t) => (m.tags as Record<string, string>)[t] ?? t).join(', ')}</span>;
}

const FLAG_TONE = { met: 'verified', unmet: 'danger', unknown: 'unverified' } as const;
const HEALTH_TONE = { ok: 'verified', unusable: 'warning', unreachable: 'danger' } as const;
const providerColumns: readonly Column<ProviderView>[] = [
  { id: 'name', header: m.providers.columns.name, cell: (p) => <span className="mono">{p.name}</span>, nowrap: true },
  { id: 'health', header: m.providers.columns.health, cell: (p) => <Pill tone={HEALTH_TONE[p.health]}>{m.providers.health[p.health]}</Pill>, nowrap: true },
  { id: 'path', header: m.providers.columns.path, cell: (p) => <span className="mono">{p.ground_path}</span>, nowrap: true },
  { id: 'requires', header: m.providers.columns.requires, cell: (p) => (p.requires.length === 0 ? <span className="muted">{m.providers.noFlags}</span>
    : <span className="row dc-pills">{p.requires.map((r) => <Pill key={r.flag} tone={FLAG_TONE[r.state]}>{`${r.flag} ${m.providers.flag[r.state]}`}</Pill>)}</span>) },
  { id: 'store', header: m.providers.columns.store, cell: (p) => <span className="mono">{p.store}</span>, nowrap: true },
  { id: 'breaker', header: m.providers.columns.breaker, cell: (p) => <span>{m.providers.breaker[p.breaker]}</span>, nowrap: true },
];

/** The grounding entries as the knowledge service sees them now. Read only. */
function Providers() {
  const query = useProviders();
  return (
    <Panel title={m.providers.title} headingLevel={2}>
      <p className="sm muted">{m.providers.note}</p>
      {query.isError ? <p className="sm muted">{m.providers.unavailable}</p> : (
        <SkeletonHandoff loading={!query.data} skeleton={<SkeletonRows label={m.providers.loading} />}>
          {query.data ? <div className="dc-scroll dc-prov-table"><Table label={m.providers.tableLabel} columns={providerColumns} rows={query.data.providers} getRowId={(p) => p.name} empty={<EmptyState title={m.providers.empty.title}>{m.providers.empty.body}</EmptyState>} /></div> : null}
        </SkeletonHandoff>
      )}
    </Panel>
  );
}

function Upload() {
  const upload = useUpload();
  // Offered only while the knowledge service says a live provider entry takes it; loading or failed means not offered.
  const okf = useProviders().data?.ingest_formats.includes('okf_v2') === true;
  const [chosen, setFormat] = useState<'plain' | 'okf_v2'>('plain');
  // A choice the service no longer offers reads as Standard, and the form says so: never dropped silently at send time.
  const format = okf ? chosen : 'plain';
  const formatGone = !okf && chosen === 'okf_v2';
  const [file, setFile] = useState<File | null>(null);
  const [audience, setAudience] = useState<Audience>('verified');
  const [tags, setTags] = useState<readonly Tag[]>(() => TAGS.filter((t) => t === new URLSearchParams(window.location.search).get('tag')));
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [key, setKey] = useState(0);
  // Which real stage the upload is in: 0 reading the file, 1 uploading, 2 stored (shown briefly).
  const [stage, setStage] = useState<0 | 1 | 2 | null>(null);
  const still = useMediaQuery('(prefers-reduced-motion: reduce)');
  const clear = useRef<number | undefined>(undefined);
  useEffect(() => () => { window.clearTimeout(clear.current); }, []);
  const err = upload.error;
  const submit = async () => {
    if (file === null) { setProblem(m.upload.pickFirst); return; }
    const bad = precheck(file);
    setProblem(bad);
    setDone(null);
    if (bad !== null) return;
    setStage(0);
    try {
      const body = { filename: file.name, content_b64: await readBase64(file), audience, tags, ...(format === 'okf_v2' ? { format } : {}) };
      setStage(1);
      const r = await upload.mutateAsync(body);
      if (still) setStage(null); else { setStage(2); clear.current = window.setTimeout(() => { setStage(null); }, 900); }
      setDone(r.id);
      setFile(null);
      setTags([]);
      setFormat('plain');
      setKey((k) => k + 1);
    } catch { setStage(null); /* shown below from upload.error */ }
  };
  return (
    <Panel title={m.upload.title} headingLevel={2}>
      <form className="dc-form" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <Field label={m.upload.file} hint={m.upload.fileHint} {...(problem === null ? {} : { error: problem })}>
          {(f) => <Input {...f} key={key} type="file" accept=".pdf,.docx,.md,.txt" onChange={(e) => { setFile(e.target.files?.[0] ?? null); setProblem(null); setDone(null); upload.reset(); }} />}
        </Field>
        <span className="dc-label" aria-hidden="true">{m.upload.audience}</span>
        <Segmented label={m.upload.audience} value={audience} options={(['verified', 'public'] as const).map((a) => ({ value: a, label: m.upload.audiences[a] }))} onChange={setAudience} />
        {okf && (
          <>
            <span className="dc-label" aria-hidden="true">{m.upload.format}</span>
            <Segmented label={m.upload.format} value={format} options={(['plain', 'okf_v2'] as const).map((f) => ({ value: f, label: m.upload.formats[f] }))} onChange={setFormat} />
            <p className="sm muted">{m.upload.formatHint}</p>
          </>
        )}
        {formatGone && <p className="sm" role="status">{m.upload.formatGone}</p>}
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
        <div><Button type="submit" variant="primary" loading={stage !== null || upload.isPending} progress={{ steps: m.upload.steps, step: stage ?? 0 }}>{upload.isPending ? m.upload.busy : m.upload.submit}</Button></div>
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
  const all = query.data?.documents;
  const [q, setQ] = useState('');
  const needle = q.trim().toLowerCase();
  // Filters the loaded list in the browser by name, title or topic words.
  const rows = all && needle !== '' ? all.filter((r) => [r.id, r.title, ...r.tags.map((t) => (m.tags as Record<string, string>)[t] ?? t)].some((s) => s.toLowerCase().includes(needle))) : all;
  const upload = can('document.approve') && <Upload />;
  // An "add a document for this topic" link arrives with ?tag=: then the form is what the reader came for.
  const fromTag = new URLSearchParams(window.location.search).has('tag');
  return (
    <div className="dc">
      <PageHeader title={m.list.title}>{m.list.note}</PageHeader>
      {fromTag && upload}
      <div className="row dc-bar">{rows && <span className="sm grow" aria-live="polite">{m.list.count(rows.length, all?.length ?? rows.length)}</span>}{all && <SearchExpand label={m.list.search} value={q} onChange={setQ} />}</div>
      <SyncProblems found={query.data?.reconciler} logBroken={query.data?.sync_log === 'broken'} />
      {query.isError && <Problem error={query.error} onRetry={() => { void query.refetch(); }} />}
      <SkeletonHandoff loading={!rows && !query.isError} skeleton={<SkeletonRows label={m.list.loading} />}>
      {rows ? (
        <div className="dc-scroll">
          <Table
            label={m.list.tableLabel}
            columns={columns}
            rows={rows}
            getRowId={(r) => r.id}
            onActivate={(r) => { navigate(href('/knowledge/documents/:doc', { doc: r.id })); }}
            empty={needle !== '' ? <EmptyState title={m.list.noMatch.title}>{m.list.noMatch.body}</EmptyState> : <EmptyState title={m.list.empty.title}>{m.list.empty.body}</EmptyState>}
          />
          <DroppedNote count={query.data?.dropped} />
        </div>
      ) : null}
      </SkeletonHandoff>
      {!fromTag && upload}
      <Providers />
    </div>
  );
}
