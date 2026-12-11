import { useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, isApiError, request, studioBlocks, type Scenario } from '@/api';
import { Can, roleName, rolesFor, useMe } from '@/auth';
import { isLiveStale, useLiveState } from '@/live';
import { Banner, Button, ConfirmDialog, DroppedNote, EmptyState, ErrorState, Field, ForbiddenNotice, IdText, Input, Link, PageHeader, Panel, PanelErrorBoundary, Pill, Select, SkeletonRows, Table, UntrustedText, href, useToast, type Column } from '@/ui';
import ToolDetail from './ToolDetail';
import { messages } from './messages';
import { toolsEndpoints, toolsKey, useConnectors, useMcpServers, useTools, type Connector, type McpServer, type GroundResult, type Tool } from './queries';
import './ToolsScreen.css';

type Verb = keyof typeof messages.verbs;
const VERBS = Object.keys(messages.verbs) as Verb[];
const stateWord = (state: keyof typeof messages.states) => messages.states[state].toLowerCase();
interface Entry { readonly id: number; readonly text: string }

/** `scenario` is for tests and the fixture demo only; the route renders it with none. */
export default function ToolsScreen({ scenario }: { readonly scenario?: Scenario }) {
  const [trail, setTrail] = useState<readonly Entry[]>([]);
  const log = (text: string) => { setTrail((t) => [{ id: t.length, text }, ...t]); };
  return (
    <>
      <PageHeader title={messages.title}>{messages.intro}</PageHeader>
      <div className="tools-grid">
        <PanelErrorBoundary what="tools"><ToolsPanel log={log} {...(scenario === undefined ? {} : { scenario })} /></PanelErrorBoundary>
        <Can action="studio.read"><PanelErrorBoundary what="studio tools"><StudioToolsPanel /></PanelErrorBoundary></Can>
        <Can action="tools.draft"><PanelErrorBoundary what="the ground check"><GroundPanel log={log} /></PanelErrorBoundary></Can>
        <PanelErrorBoundary what="connectors"><ConnectorsPanel log={log} /></PanelErrorBoundary>
        <PanelErrorBoundary what="MCP servers"><McpPanel /></PanelErrorBoundary>
        <Panel title={messages.trail.title}>
          <p className="tools-note">{messages.trail.note}</p>
          {trail.length === 0 ? <p>{messages.trail.empty}</p> : (
            <ul className="tools-trail" aria-label={messages.trail.label}>{trail.map((e) => <li key={e.id}>{e.text}</li>)}</ul>
          )}
        </Panel>
      </div>
    </>
  );
}

function ToolsPanel({ scenario, log }: { readonly scenario?: Scenario; readonly log: (t: string) => void }) {
  const query = useTools(scenario);
  const me = useMe();
  const stale = isLiveStale(useLiveState().status);
  const [dialog, setDialog] = useState<{ readonly name: string; readonly verb: Verb; readonly open: boolean; readonly n: number } | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const refetch = () => { void query.refetch(); };

  if (query.isError) {
    const error = query.error;
    if (isApiError(error) && error.forbidden) return <ForbiddenNotice what={messages.forbiddenWhat} needed={rolesFor('tools.read')} yours={roleName(me.roles)} />;
    return <ErrorState title={messages.error.title} onRetry={refetch} reference={isApiError(error) ? error.ref : undefined}>{messages.error.body}</ErrorState>;
  }
  if (!query.data) return <SkeletonRows label={messages.loading} />;
  const tools = query.data.items;
  const custom = tools.filter((t) => !t.builtin);
  const allColumns: readonly Column<Tool>[] = [
    { id: 'tool', header: messages.columns.tool, cell: (t) => <span className="tools-nowrap"><b>{t.title}</b> <span className="mono">{t.name}</span></span>, sortValue: (t) => t.title },
    { id: 'connector', header: messages.columns.connector, nowrap: true, cell: (t) => (t.connector === null ? messages.noConnector : <span className="mono tools-nowrap">{t.connector}</span>) },
    { id: 'state', header: messages.columns.state, nowrap: true, cell: (t) => (t.builtin ? <Pill tone="verified">{messages.builtIn}</Pill> : <Pill tone={messages.stateTone[t.state]}>{messages.states[t.state]}</Pill>) },
    { id: 'kind', header: messages.columns.kind, nowrap: true, cell: (t) => (t.kind === null ? null : messages.kinds[t.kind] ?? t.kind) },
    { id: 'sideEffect', header: messages.columns.sideEffect, nowrap: true, cell: (t) => (t.side_effect === null ? null : messages.sideEffects[t.side_effect] ?? t.side_effect) },
    {
      id: 'breaker', header: messages.columns.breaker, nowrap: true,
      cell: (t) => (t.breaker === null ? messages.noBreaker : <Pill tone={messages.breakerTone[t.breaker] ?? 'unverified'}>{messages.breakers[t.breaker] ?? t.breaker}</Pill>),
    },
    {
      id: 'details', header: messages.columns.details,
      cell: (t) => (t.builtin ? null : <Button size="sm" aria-label={messages.detail.open(t.title)} onClick={() => { setSelected(t.name); }}>{messages.columns.details}</Button>),
    },
    {
      id: 'actions', header: messages.columns.actions,
      cell: (t) => {
        const verb = VERBS.find((x) => messages.verbs[x].from === t.state);
        if (t.builtin || verb === undefined) return null;
        const { label } = messages.verbs[verb];
        return (
          <Can action="tools.transition">
            <Button size="sm" aria-label={messages.stepLabel(label, t.title)}
              onClick={() => { setDialog((d) => ({ name: t.name, verb, open: true, n: (d?.n ?? 0) + 1 })); }}>
              {label}
            </Button>
          </Can>
        );
      },
    },
  ];
  const columns = custom.length > 0 ? allColumns : allColumns.filter((c) => c.id !== 'details' && c.id !== 'actions');
  const picked = tools.find((t) => t.name === selected);
  const chosen = dialog && tools.find((t) => t.name === dialog.name);
  return (
    <>
      {custom.length === 0 && (
        <EmptyState title={messages.empty.title} action={<Button size="sm" onClick={refetch}>{messages.empty.again}</Button>}>{messages.empty.body}</EmptyState>
      )}
      <Panel title={messages.title} body="flat">
        <Table label={messages.tableLabel} columns={columns} rows={tools} getRowId={(t) => t.name} stale={stale} />
      </Panel>
      <DroppedNote count={query.data.dropped} />
      {picked && (
        <ToolDetail key={picked.name} tool={picked} onClose={() => { setSelected(null); }} />
      )}
      {dialog && chosen && (
        <MoveDialog key={dialog.n} open={dialog.open} tool={chosen} verb={dialog.verb} log={log} onClose={() => { setDialog((d) => d && { ...d, open: false }); }} />
      )}
    </>
  );
}

/** Http, sql, system and MCP tools built in the studio. They move through Workflows, so each row links there. */
function StudioToolsPanel() {
  const query = useQuery(apiQuery(studioBlocks));
  const m = messages.studio;
  if (query.isError) return <ErrorState title={m.error} onRetry={() => { void query.refetch(); }} reference={isApiError(query.error) ? query.error.ref : undefined}>{messages.error.body}</ErrorState>;
  if (!query.data) return <SkeletonRows label={m.loading} />;
  const rows = query.data.items.filter((o) => o.kind === 'tool' && o.backend !== undefined && o.backend !== 'builtin');
  const columns: readonly Column<(typeof rows)[number]>[] = [
    { id: 'tool', header: messages.columns.tool, cell: (o) => <span className="tools-nowrap"><b>{o.title ?? o.name}</b> <Link to={href('/workflows/:kind/:name', { kind: 'tool', name: o.name })} className="mono" aria-label={m.open(o.name)}>{o.name}</Link></span>, sortValue: (o) => o.title ?? o.name },
    { id: 'kind', header: messages.columns.kind, nowrap: true, cell: (o) => m.kinds[o.backend ?? ''] ?? o.backend },
    { id: 'capabilities', header: m.capabilities, cell: (o) => (o.capabilities === undefined ? null : (
      <span className="tools-nowrap">
        {o.capabilities.map((c) => <Pill key={c} tone={c === 'read' ? 'verified' : 'warning'}>{m.capability[c] ?? c}</Pill>)}
        {o.assumed === true && <span className="sm muted"> {m.assumed}</span>}
      </span>)) },
    { id: 'state', header: messages.columns.state, nowrap: true, cell: (o) => (o.live ? <Pill tone={o.live.disabled ? 'warning' : 'verified'}>{o.live.disabled ? m.disabled : m.live(o.live.version)}</Pill> : <Pill tone="unverified">{m.notLive}</Pill>) },
  ];
  return (
    <Panel title={m.title} body="flat">
      <p className="tools-note tools-pad">{m.note}</p>
      {rows.length === 0 ? <p>{m.empty}</p> : <Table label={m.tableLabel} columns={columns} rows={rows} getRowId={(o) => o.name} />}
    </Panel>
  );
}

function MoveDialog({ open, tool, verb, log, onClose }: { readonly open: boolean; readonly tool: Tool; readonly verb: Verb; readonly log: (t: string) => void; readonly onClose: () => void }) {
  const client = useQueryClient();
  const { push } = useToast();
  const v = messages.verbs[verb];
  const [problem, setProblem] = useState<{ title: string; body: string; ref?: string; items?: readonly string[] } | null>(null);
  const refresh = () => client.invalidateQueries({ queryKey: toolsKey() });
  const move = useMutation({
    mutationFn: () => request(toolsEndpoints[verb], { params: { name: tool.name } }),
    onSuccess: async () => {
      await refresh();
      push({ tone: 'success', ...messages.done(tool.title, stateWord(v.to)) });
      log(messages.trail.row(tool.title, messages.trail.moved(stateWord(v.to))));
      onClose();
    },
    onError: (error) => {
      const status = isApiError(error) ? error.status : undefined;
      const listed: unknown = isApiError(error) && error.status === 422 ? error.details?.['problems'] : undefined;
      const items = Array.isArray(listed) ? listed.filter((x): x is string => typeof x === 'string') : [];
      const p = items.length > 0 ? { ...messages.problem.checklist, items } : status === 409 ? messages.problem.illegal : status === 403 ? messages.problem.forbidden : status === 404 ? messages.problem.notFound : messages.problem.other;
      setProblem({ ...p, ...(isApiError(error) && error.ref !== undefined ? { ref: error.ref } : {}) });
      log(messages.trail.row(tool.title, messages.trail.refused(v.label)));
      if (status === 409 || status === 404) void refresh();
    },
  });
  const m = messages.dialog;
  return (
    <ConfirmDialog
      open={open}
      title={m.title(v.label, tool.title)}
      consequence={m.consequence(tool.title, stateWord(v.from), stateWord(v.to), v.effect)}
      confirmLabel={messages.stepLabel(v.label, tool.title)}
      busy={move.isPending}
      problem={problem && (
        <Banner tone="danger" title={problem.title}>
          {problem.body}{problem.ref !== undefined && <> {m.reference} <IdText value={problem.ref} label="reference" copy /></>}
          {problem.items && <ul className="tools-reasons">{problem.items.map((x) => <li key={x}><UntrustedText text={x} /></li>)}</ul>}
        </Banner>
      )}
      onConfirm={() => { move.mutate(); }}
      onCancel={onClose}
    />
  );
}

function GroundPanel({ log }: { readonly log: (t: string) => void }) {
  const g = messages.ground;
  const [kind, setKind] = useState<'tool' | 'agent'>('tool');
  const [name, setName] = useState('');
  const [connector, setConnector] = useState('');
  const [tools, setTools] = useState('');
  const [policy, setPolicy] = useState('');
  const check = useMutation({
    mutationFn: () => request(toolsEndpoints.groundCheck, {
      body: { kind, name: name.trim(), ...(connector.trim() === '' ? {} : { connector: connector.trim() }), tools: kind === 'agent' ? tools.split(',').map((s) => s.trim()).filter(Boolean) : [], policy_text: policy },
    }),
    onSuccess: (r) => { log(messages.trail.row(name.trim(), messages.trail.checked(r.ok))); },
  });
  return (
    <Panel title={g.title}>
      <form className="tools-form" onSubmit={(e) => { e.preventDefault(); check.mutate(); }}>
        <p className="tools-note">{g.intro}</p>
        <Field label={g.kind}>{(c) => <Select {...c} value={kind} options={[{ value: 'tool', label: g.tool }, { value: 'agent', label: g.agent }]} onValueChange={(v) => { setKind(v === 'agent' ? 'agent' : 'tool'); }} />}</Field>
        <Field label={g.name}>{(c) => <Input {...c} value={name} maxLength={40} required onChange={(e) => { setName(e.target.value); }} />}</Field>
        {kind === 'tool'
          ? <Field label={g.connector} hint={g.connectorHint}>{(c) => <Input {...c} value={connector} maxLength={40} onChange={(e) => { setConnector(e.target.value); }} />}</Field>
          : <Field label={g.tools} hint={g.toolsHint}>{(c) => <Input {...c} value={tools} onChange={(e) => { setTools(e.target.value); }} />}</Field>}
        <Field label={g.policy} hint={g.policyHint}>{(c) => <textarea {...c} value={policy} maxLength={8000} onChange={(e) => { setPolicy(e.target.value); }} />}</Field>
        <div><Button type="submit" variant="primary" loading={check.isPending} {...(name.trim() === '' ? { disabledReason: 'Enter a name first' } : {})}>{g.run}</Button></div>
        {check.isError && <Banner tone="danger" title={g.didNotRun.title}>{g.didNotRun.body}</Banner>}
        {check.data && <GroundResultView result={check.data} />}
      </form>
    </Panel>
  );
}

/** A pass is information. It is never an approval, so nothing here calls a lifecycle route. */
function GroundResultView({ result }: { readonly result: GroundResult }) {
  const g = messages.ground;
  return (
    <div role="status" aria-label={g.result}>
      <Pill tone={result.ok ? 'verified' : 'danger'}>{result.ok ? g.pass : g.fail}</Pill>{' '}<span>{g.noEffect}</span>
      {result.ok ? <p>{g.noReasons}</p> : (
        <ul className="tools-reasons">
          {result.reasons.map((r, i) => (
            <li key={`${String(i)}-${r.code}-${r.subject}`}>
              {g.subject(r.subject)}{g.codes[r.code] ?? g.unknownCode}.{r.line !== '' && <> <UntrustedText text={r.line} /></>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ConnectorsPanel({ log }: { readonly log: (t: string) => void }) {
  const c = messages.connectors;
  const query = useConnectors();
  const [dialog, setDialog] = useState<{ readonly open: boolean; readonly n: number } | null>(null);
  let body: ReactNode;
  if (query.isError) body = <ErrorState title={c.error.title} onRetry={() => { void query.refetch(); }}>{c.error.body}</ErrorState>;
  else if (!query.data) body = <SkeletonRows label={messages.loading} />;
  else if (query.data.items.length === 0) body = <p>{c.empty}</p>;
  else {
    const columns: readonly Column<Connector>[] = [
      { id: 'id', header: c.columns.id, cell: (x) => <span className="mono">{x.id}</span> },
      { id: 'host', header: c.columns.host, cell: (x) => <span className="mono">{x.host}</span> },
      { id: 'port', header: c.columns.port, cell: (x) => <span className="mono">{x.port}</span> },
    ];
    body = <Table label={c.tableLabel} columns={columns} rows={query.data.items} getRowId={(x) => x.id} />;
  }
  return (
    <Panel title={c.title} body="flat" actions={<Can action="tools.draft"><Button size="sm" onClick={() => { setDialog((d) => ({ open: true, n: (d?.n ?? 0) + 1 })); }}>{c.add}</Button></Can>}>
      <p className="tools-note">{c.owner}</p>
      {body}
      <DroppedNote count={query.data?.dropped} />
      {dialog && <AddHostDialog key={dialog.n} open={dialog.open} log={log} onClose={() => { setDialog((d) => d && { ...d, open: false }); }} />}
    </Panel>
  );
}

/** Read-only: an operator registers MCP servers from the shell, so there is no add or edit here. */
function McpPanel() {
  const m = messages.mcp;
  const query = useMcpServers();
  let body: ReactNode;
  if (query.isError) body = <ErrorState title={m.error} onRetry={() => { void query.refetch(); }}>{messages.error.body}</ErrorState>;
  else if (!query.data) body = <SkeletonRows label={m.loading} />;
  else if (query.data.status !== 'ok') body = <p className="tools-pad">{query.data.status === 'off' ? m.off : m.down}</p>;
  else if (query.data.items.length === 0) body = <p className="tools-pad">{m.empty}</p>;
  else {
    const columns: readonly Column<McpServer>[] = [
      { id: 'name', header: m.columns.name, cell: (s) => <span className="mono">{s.name}</span> },
      { id: 'host', header: m.columns.host, cell: (s) => <span className="mono">{s.host}</span> },
      { id: 'status', header: m.columns.status, nowrap: true, cell: (s) => <Pill tone={s.reachable ? 'verified' : 'warning'}>{s.reachable ? m.reachable : m.unreachable}</Pill> },
      {
        id: 'tools', header: m.columns.tools,
        cell: (s) => (s.tools.length === 0 ? m.noTools : (
          <ul className="tools-mcp-tools">{s.tools.map((t) => <li key={t.name}><span className="mono">{t.name}</span>{t.description !== '' && <> <UntrustedText text={t.description} /></>}</li>)}</ul>
        )),
      },
    ];
    body = <Table label={m.tableLabel} columns={columns} rows={query.data.items} getRowId={(s) => s.name} />;
  }
  return (
    <Panel title={m.title} body="flat">
      <p className="tools-note tools-pad">{m.note}</p>
      {body}
    </Panel>
  );
}

/** Exists to show the owner-only refusal: the server always answers 403 and writes an audit row. */
function AddHostDialog({ open, log, onClose }: { readonly open: boolean; readonly log: (t: string) => void; readonly onClose: () => void }) {
  const c = messages.connectors;
  const [id, setId] = useState('');
  const [host, setHost] = useState('');
  const [port, setPort] = useState('443');
  const [problem, setProblem] = useState<{ title: string; body: string; code?: string; ref?: string } | null>(null);
  const portNum = Number(port);
  const portOk = Number.isInteger(portNum) && portNum >= 1 && portNum <= 65535;
  const add = useMutation({
    mutationFn: () => request(toolsEndpoints.addConnector, { body: { id: id.trim(), host: host.trim(), port: portNum } }),
    onError: (error) => {
      const refused = isApiError(error) && error.status === 403;
      setProblem({ ...(refused ? c.refused : c.other), ...(isApiError(error) && error.code !== undefined ? { code: error.code } : {}), ...(isApiError(error) && error.ref !== undefined ? { ref: error.ref } : {}) });
      log(messages.trail.row(id.trim(), messages.trail.refused('Adding a host')));
    },
  });
  return (
    <ConfirmDialog
      open={open}
      title={c.addTitle}
      consequence={c.addNote}
      confirmLabel={c.confirm}
      busy={add.isPending}
      {...(id.trim() === '' || host.trim() === '' ? { disabledReason: 'Enter a name and a host' } : !portOk ? { disabledReason: c.badPort } : {})}
      problem={problem && (
        <Banner tone="danger" title={problem.title}>
          {problem.body}{problem.code !== undefined && <> <span className="mono">{problem.code}</span></>}{problem.ref !== undefined && <> {messages.dialog.reference} <IdText value={problem.ref} label="reference" copy /></>}
        </Banner>
      )}
      onConfirm={() => { add.mutate(); }}
      onCancel={onClose}
    >
      <Field label={c.id}>{(f) => <Input {...f} value={id} maxLength={40} onChange={(e) => { setId(e.target.value); }} />}</Field>
      <Field label={c.host}>{(f) => <Input {...f} value={host} maxLength={253} onChange={(e) => { setHost(e.target.value); }} />}</Field>
      <Field label={c.port}>{(f) => <Input {...f} inputMode="numeric" value={port} onChange={(e) => { setPort(e.target.value); }} />}</Field>
    </ConfirmDialog>
  );
}
