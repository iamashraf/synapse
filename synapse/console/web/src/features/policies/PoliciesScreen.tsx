import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, request, type RetrievalBody, type RetrievalItem } from '@/api';
import { Banner, Button, ErrorState, Field, Input, PageHeader, Panel, PanelErrorBoundary, Select, SkeletonRows, useToast } from '@/ui';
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
  const query = useQuery(apiQuery(endpoints.retrieval));
  if (query.data) {
    return (
      <>
        {query.data.items.map((item) => <ScopePanel key={item.scope} item={item} sampling={query.data.sampling} />)}
        <p className="muted">{m.indexNote}</p>
      </>
    );
  }
  if (query.isError) return <ErrorState title={m.error.title} onRetry={() => { void query.refetch(); }}>{m.error.body}</ErrorState>;
  return <SkeletonRows label={m.loading} />;
}

function ScopePanel({ item, sampling }: { readonly item: RetrievalItem; readonly sampling: boolean }) {
  const client = useQueryClient();
  const { push } = useToast();
  const s = item.settings;
  const [draft, setDraft] = useState<Draft>({ topK: String(s.topK), temperature: asText(s.temperature), topP: asText(s.topP), citation: s.citationRequired });
  const [problem, setProblem] = useState<string | null>(null);
  const name = m.scopeLabel(item.scope);
  const save = useMutation({
    mutationFn: (body: RetrievalBody) =>
      request(endpoints.saveRetrieval, { params: { scope: item.scope }, body }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: apiQuery(endpoints.retrieval).queryKey });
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
      <Field label={m.fields.citation.label} {...(item.citationLocked ? { hint: m.locked } : {})}>
        {(c) => (
          <Select {...c} disabled={item.citationLocked} value={draft.citation ? 'yes' : 'no'} options={[{ value: 'yes', label: m.fields.citation.required }, { value: 'no', label: m.fields.citation.optional }]} onValueChange={(v) => { set({ citation: v === 'yes' }); }} />
        )}
      </Field>
      <Button variant="primary" loading={save.isPending} aria-label={m.saveFor(name)} onClick={submit}>{m.save}</Button>
    </Panel>
  );
}
