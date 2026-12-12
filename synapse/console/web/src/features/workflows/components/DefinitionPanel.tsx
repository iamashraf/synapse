import { keepPreviousData, useMutation, useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { apiQuery, mcpServers, request, saveDraft, studioForm, type Body, type McpServer } from '@/api';
import { useGuard } from '@/auth';
import { Banner, Button, ErrorState, Panel, SkeletonRows, useLeaveWarning, useToast } from '@/ui';
import { SchemaForm } from '../form/SchemaForm';
import { prune, type FormSpec } from '../form/schema';
import { messages } from '../messages';
import { Problem } from '../Problem';
import { ifMatch, studioEndpoints, useRefresh, type Detail } from '../queries';

const m = messages.definition;
/** Flows have the canvas and bindings have the Phone numbers screen; every other kind has this form. */
export const FORM_KINDS: readonly string[] = ['tool', 'guardrail', 'policy', 'template', 'agent'];

interface Props { readonly detail: Detail; readonly onDirty: (dirty: boolean) => void }

/** The draft as a form. Closed once there are versions, so the lifecycle stays in view. */
export function DefinitionPanel({ detail, onDirty }: Props) {
  const [open, setOpen] = useState(detail.versions.items.length === 0);
  if (!open) {
    return <Panel title={m.title} actions={<Button onClick={() => { setOpen(true); }}>{m.edit}</Button>}><p className="muted">{m.closed}</p></Panel>;
  }
  return <Loaded detail={detail} onDirty={onDirty} />;
}

export function withMcpChoices(spec: FormSpec, servers: readonly McpServer[]): FormSpec {
  if (servers.length === 0) return spec;
  const tools = Object.fromEntries(servers.filter((s) => s.tools.length > 0).map((s) => [`mcp.tool@${s.name}`, s.tools.map((t) => ({ value: t.name, label: t.name }))]));
  return { ...spec, choices: { ...spec.choices, 'mcp.server': servers.map((s) => ({ value: s.name, label: s.name })), ...tools } };
}

function Loaded({ detail, onDirty }: Props) {
  const { kind, name, draft } = detail;
  const latest = detail.versions.items.at(-1)?.version;
  const formSpec = useQuery(apiQuery(studioForm, { params: { kind, name } }));
  const servers = useQuery(apiQuery(mcpServers));
  // the MCP server field becomes a pick-list of the registered servers; with none listed (or no right to read them) it stays free text
  const spec = kind === 'tool' && formSpec.data ? { ...formSpec, data: withMcpChoices(formSpec.data as unknown as FormSpec, servers.data?.items ?? []) } : formSpec;
  // with no draft the form starts from the latest version; saving then opens a new draft
  const source = useQuery({
    queryKey: ['studioBody', kind, name, draft === null ? latest : `rev${String(draft.rev)}`],
    queryFn: ({ signal }) => (draft === null
      ? request(studioEndpoints.versionBody, { params: { kind, name, v: latest ?? '' }, signal })
      : request(studioEndpoints.draftBody, { params: { kind, name }, signal })),
    placeholderData: keepPreviousData, // a save moves the rev: the editor stays mounted instead of dropping to a skeleton and losing what was typed since
  });
  const failed = spec.isError || source.isError;
  if (failed || !spec.data || !source.data) {
    return (
      <Panel title={m.title}>
        {failed ? <ErrorState title={m.loadFailed} onRetry={() => { void spec.refetch(); void source.refetch(); }} /> : <SkeletonRows label={m.loading} />}
      </Panel>
    );
  }
  return <Editor detail={detail} spec={spec.data as FormSpec} body={source.data.body} rev={draft?.rev ?? null} masked={source.data.masked === true} settled={!source.isPlaceholderData} onDirty={onDirty} />;
}

function Editor({ detail, spec, body, rev, masked, settled, onDirty }: Props & {
  readonly spec: FormSpec; readonly body: Body; readonly rev: number | null; readonly masked: boolean; readonly settled: boolean;
}) {
  const { kind, name } = detail;
  const guard = useGuard();
  const refresh = useRefresh();
  const { push } = useToast();
  const [state, setState] = useState(() => ({ rev, base: body, value: body }));
  const save = useMutation({
    mutationFn: (sent: Body) => guard(() => request(saveDraft, {
      params: { kind, name }, body: { body: prune(sent) },
      headers: state.rev === null ? { 'If-None-Match': '*' } : ifMatch(state.rev),
    })),
    onSuccess: async (saved, sent) => {
      // what was typed after Save was pressed stays an unsaved change
      setState((s) => ({ rev: saved.rev, base: sent, value: s.value }));
      await refresh();
      push({ tone: 'success', title: m.saved, body: m.savedBody });
    },
  });
  const dirty = JSON.stringify(state.value) !== JSON.stringify(state.base);
  const moved = state.rev !== rev && !save.isPending; // while a save refreshes, the new rev is ahead of the prop
  const load = () => { setState({ rev, base: body, value: body }); };
  if (moved && !dirty && settled) load();
  useEffect(() => { onDirty(dirty); }, [dirty, onDirty]);
  useLeaveWarning(dirty ? m.leave : null);
  return (
    <Panel title={m.title}>
      <form className="wf-card" aria-label={m.title} noValidate onSubmit={(e) => { e.preventDefault(); if (dirty || state.rev === null) save.mutate(state.value); }}>
        {masked && <Banner tone="warning" title={m.masked}>{m.maskedBody}</Banner>}
        {moved && dirty && settled && <Banner tone="warning" title={m.moved}><Button onClick={load}>{m.loadLatest}</Button></Banner>}
        <fieldset className="wf-plain" disabled={masked}>
          <SchemaForm spec={spec} value={state.value} issues={dirty ? [] : detail.draft?.lastValidation?.issues ?? []}
            onChange={(value) => { setState((s) => ({ ...s, value })); }} />
        </fieldset>
        {save.isError && <Problem error={save.error} />}
        {!masked && (
          <div className="wf-save">
            <Button type="submit" variant={dirty ? 'primary' : 'default'} loading={save.isPending} {...(!dirty && state.rev !== null ? { disabledReason: m.nothingToSave, reasonAs: 'tooltip' as const } : {})}>{m.save}</Button>
            <span className="sm muted" role="status">{dirty ? m.unsaved : ''}</span>
          </div>
        )}
      </form>
    </Panel>
  );
}
