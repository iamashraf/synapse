import { useId, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, isApiError, request, type RetrievalBody } from '@/api';
import { retrieval, saveRetrieval, type RetrievalItem } from '@/api/retrieval';
import { Banner, Button, ErrorState, Field, ForbiddenState, Input, PageHeader, Panel, PanelErrorBoundary, Select, SkeletonRows, useToast } from '@/ui';
import { messages } from './messages';
import { saveProblem, toBody, type Draft } from './problem';

const m = messages;
const asText = (n: number | null) => (n === null ? '' : String(n));

export default function PoliciesScreen() {
  return (
    <>
      <PageHeader title={m.title}>{m.intro}</PageHeader>
      <PanelErrorBoundary what="policy settings">
        <Scopes />
      </PanelErrorBoundary>
    </>
  );
}

function Scopes() {
  const query = useQuery(apiQuery(retrieval));
  if (query.data) {
    return (
      <>
        {query.data.items.map((item) => <ScopePanel key={item.scope} item={item} sampling={query.data.sampling} embeddings={query.data.embeddings} />)}
        <p className="muted">{m.citations}</p>
        <p className="muted">{m.indexNote}</p>
      </>
    );
  }
  if (query.isError && isApiError(query.error) && query.error.forbidden) return <ForbiddenState>{m.forbidden}</ForbiddenState>;
  if (query.isError) return <ErrorState title={m.error.title} onRetry={() => { void query.refetch(); }}>{m.error.body}</ErrorState>;
  return <SkeletonRows label={m.loading} />;
}

const seed = (s: RetrievalItem['settings']): Draft => ({
  topK: String(s.topK), temperature: asText(s.temperature), topP: asText(s.topP),
  method: s.method, minScore: asText(s.minScore), chunkTokens: String(s.chunkTokens), chunkOverlap: String(s.chunkOverlap), embedding: s.embedding, answerCache: s.answerCache, cacheSimilarity: String(s.cacheSimilarity),
});

function ScopePanel({ item, sampling, embeddings }: { readonly item: RetrievalItem; readonly sampling: boolean; readonly embeddings: readonly string[] }) {
  const client = useQueryClient();
  const { push } = useToast();
  const s = item.settings;
  const [draft, setDraft] = useState<Draft>(() => seed(s));
  // The server copy changed (another admin saved): a clean form follows it, an edited one stays, so a Save never silently reverts what was not edited here.
  const [base, setBase] = useState(JSON.stringify(seed(s)));
  if (JSON.stringify(seed(s)) !== base) {
    if (JSON.stringify(draft) === base) setDraft(seed(s));
    setBase(JSON.stringify(seed(s)));
  }
  const [problem, setProblem] = useState<string | null>(null);
  const cacheHint = useId();
  const name = m.scopeLabel(item.scope);
  const save = useMutation({
    mutationFn: (body: RetrievalBody) =>
      request(saveRetrieval, { params: { scope: item.scope }, body }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: apiQuery(retrieval).queryKey });
      push({ tone: 'success', title: m.saved(name) });
    },
    onError: (error) => { setProblem(saveProblem(error)); },
  });
  const set = (patch: Partial<Draft>) => { setDraft({ ...draft, ...patch }); setProblem(null); };
  const submit = () => {
    const out = toBody(draft, sampling);
    if ('problem' in out) setProblem(out.problem);
    else save.mutate(out.body);
  };
  return (
    <Panel title={name}>
      {problem !== null && <Banner tone="danger" title={problem} />}
      <Field label={m.fields.topK.label} hint={m.fields.topK.hint}>
        {(c) => <Input {...c} inputMode="numeric" value={draft.topK} onChange={(e) => { set({ topK: e.target.value }); }} />}
      </Field>
      {sampling && (
        <>
          <Field label={m.fields.temperature.label} hint={m.fields.temperature.hint}>
            {(c) => <Input {...c} inputMode="decimal" value={draft.temperature} onChange={(e) => { set({ temperature: e.target.value }); }} />}
          </Field>
          <Field label={m.fields.topP.label} hint={m.fields.topP.hint}>
            {(c) => <Input {...c} inputMode="decimal" value={draft.topP} onChange={(e) => { set({ topP: e.target.value }); }} />}
          </Field>
        </>
      )}
      <Field label={m.fields.method.label} hint={m.fields.method.hint}>
        {(c) => (
          <Select {...c} value={draft.method} options={Object.entries(m.methods).map(([value, label]) => ({ value, label }))} onValueChange={(v) => { set({ method: v as Draft['method'] }); }} />
        )}
      </Field>
      <Field label={m.fields.minScore.label} hint={m.fields.minScore.hint}>
        {(c) => <Input {...c} inputMode="decimal" value={draft.minScore} onChange={(e) => { set({ minScore: e.target.value }); }} />}
      </Field>
      <Field label={m.fields.chunkTokens.label} hint={m.fields.chunkTokens.hint}>
        {(c) => <Input {...c} inputMode="numeric" value={draft.chunkTokens} onChange={(e) => { set({ chunkTokens: e.target.value }); }} />}
      </Field>
      <Field label={m.fields.chunkOverlap.label} hint={m.fields.chunkOverlap.hint}>
        {(c) => <Input {...c} inputMode="numeric" value={draft.chunkOverlap} onChange={(e) => { set({ chunkOverlap: e.target.value }); }} />}
      </Field>
      <Field label={m.fields.embedding.label} hint={m.fields.embedding.hint}>
        {(c) => <Select {...c} value={draft.embedding} options={embeddings.map((value) => ({ value, label: value }))} onValueChange={(v) => { set({ embedding: v }); }} />}
      </Field>
      <div className="field">
        <label className="chk">
          <input type="checkbox" aria-describedby={cacheHint} checked={draft.answerCache} onChange={(e) => { set({ answerCache: e.target.checked }); }} /> {m.fields.answerCache.label}
        </label>
        <span className="hint" id={cacheHint}>{m.fields.answerCache.hint}</span>
      </div>
      <Field label={m.fields.cacheSimilarity.label} hint={m.fields.cacheSimilarity.hint}>
        {(c) => <Input {...c} inputMode="decimal" value={draft.cacheSimilarity} onChange={(e) => { set({ cacheSimilarity: e.target.value }); }} />}
      </Field>
      <Button variant="primary" loading={save.isPending} aria-label={m.saveFor(name)} onClick={submit}>{m.save}</Button>
    </Panel>
  );
}
