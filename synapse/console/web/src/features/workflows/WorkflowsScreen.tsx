import { useState } from 'react';
import { isApiError, request, useBlocks } from '@/api';
import { Can, StepUpProvider, roleName, rolesFor, useCan, useMe } from '@/auth';
import { Button, DroppedNote, EmptyState, ErrorState, ForbiddenNotice, Link, Menu, PageHeader, Panel, PanelErrorBoundary, Pill, Select, SkeletonRows, Table, formatVersion, href, useRouter, type Column, type MenuItem } from '@/ui';
import { ActionDialog, type Action } from './ActionDialog';
import { Badges, GateBadge, LiveNote } from './Badges';
import { messages } from './messages';
import { DRAFT_KINDS, NewDraft, type DraftKind } from './NewDraft';
import { NewTool } from './NewTool';
import { KINDS, studioEndpoints, useKill, type Summary } from './queries';
import './workflows.css';

const m = messages.list;
export const detailPath = (kind: string, name: string) => href('/workflows/:kind/:name', { kind, name });

/** The studio lifecycle, object by object. Every control is role-gated here and enforced by the server. */
export default function WorkflowsScreen() {
  return (
    <StepUpProvider>
      <PageHeader title={messages.title}>{messages.intro}</PageHeader>
      <div className="wf-stack">
        <LiveNote />
        <PanelErrorBoundary what="the kill switch"><KillSwitch /></PanelErrorBoundary>
        <PanelErrorBoundary what="workflows"><ObjectList /></PanelErrorBoundary>
      </div>
    </StepUpProvider>
  );
}

function ObjectList() {
  const me = useMe();
  const [kind, setKind] = useState<string>(() => KINDS.find((k) => k === new URLSearchParams(window.location.search).get('kind')) ?? 'all');
  const query = useBlocks(kind);
  const everything = useBlocks('all'); // the same query as `query` while the kind is 'all'
  if (query.isError) {
    if (isApiError(query.error) && query.error.forbidden) return <ForbiddenNotice what={messages.forbiddenWhat} needed={rolesFor('studio.read')} yours={roleName(me.roles)} />;
    return <ErrorState title={messages.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(query.error) ? query.error.ref : undefined}>{messages.error.body}</ErrorState>;
  }
  if (!query.data) return <SkeletonRows label={messages.loading} />;
  const rows = query.data.items;
  const create = <NewObject taken={(k: string) => (k === kind ? rows : everything.data?.items ?? []).filter((o) => o.kind === k).map((o) => o.name)} />;
  if (kind === 'all' && rows.length === 0) {
    return (
      <>
        <EmptyState title={m.emptyTitle} action={<>{create}<Can action="studio.chat"><Link to="/builder" className="btn sm">{m.toBuilder}</Link></Can></>}>
          {m.emptyBody}
        </EmptyState>
        <DroppedNote count={query.data.dropped} />
      </>
    );
  }
  const columns: readonly Column<Summary>[] = [
    {
      id: 'name', header: m.columns.name, sortValue: (o) => o.name,
      cell: (o) => <Link to={detailPath(o.kind, o.name)} className="mono wf-nowrap" aria-label={m.open(o.name)}>{o.name}</Link>,
    },
    { id: 'kind', header: m.columns.kind, cell: (o) => messages.kindLabel(o.kind) },
    { id: 'draft', header: m.columns.draft, cell: (o) => (o.draftRev === null ? <span className="muted">{m.noDraft}</span> : m.rev(o.draftRev)) },
    {
      id: 'latest', header: m.columns.latest,
      cell: (o) => (o.latest === null ? <span className="muted">{m.nothing}</span> : (
        <span className="wf-nowrap"><span className="mono">{formatVersion(o.latest.version)}</span> {messages.states[o.latest.state] ?? o.latest.state}</span>
      )),
    },
    { id: 'test', header: m.columns.test, cell: (o) => (o.test === null ? <span className="muted">{messages.noTest}</span> : <Pill tone="unverified" icon="flow">{messages.envTest(formatVersion(o.test.version))}</Pill>) },
    { id: 'live', header: m.columns.live, cell: (o) => (o.live === null ? <span className="muted">{messages.noLive}</span> : <Pill tone="verified">{messages.envLive(formatVersion(o.live.version))}</Pill>) },
    { id: 'gate', header: m.columns.gate, cell: (o) => <GateBadge status={o.gate} /> },
    { id: 'flags', header: m.columns.flags, cell: (o) => <Badges disabled={o.live?.disabled ?? false} regate={o.live?.regate ?? false} /> },
  ];
  return (
    <div className="wf-objects">
    <Panel
      title={m.title}
      body="flat"
      actions={
        <>
          <span className="wf-filter">
            <label className="sm muted" htmlFor="wf-kind">{m.filter}</label>
            <Select id="wf-kind" value={kind} onValueChange={setKind}
              options={[{ value: 'all', label: m.all }, ...KINDS.map((k) => ({ value: k, label: messages.kindLabel(k) }))]} />
          </span>
          {create}
        </>
      }
      {...(query.data.next === null ? {} : { footer: <span className="sm muted">{m.more}</span> })}
    >
      <Table
        label={m.tableLabel}
        columns={columns}
        rows={rows}
        getRowId={(o) => `${o.kind}:${o.name}`}
        rowAttrs={(o) => ({ 'data-testid': `wf-row-${o.kind}-${o.name}` })}
        stickyFirstColumn
        empty={<EmptyState title={m.emptyKindTitle}>{m.emptyKindBody}</EmptyState>}
      />
      <DroppedNote count={query.data.dropped} />
    </Panel>
    </div>
  );
}

/** One "New" menu: each entry the role can use, leading to where that kind is made. */
function NewObject({ taken }: { readonly taken: (kind: string) => readonly string[] }) {
  const can = useCan();
  const { navigate } = useRouter();
  const [tool, setTool] = useState(false);
  const [draft, setDraft] = useState<DraftKind | null>(null);
  const c = messages.create;
  const items: MenuItem[] = [
    ...(can('studio.build') ? [{ label: c.tool, onSelect: () => { setTool(true); } }] : []),
    ...(can('studio.build') ? DRAFT_KINDS.map((k) => ({ label: c[k], onSelect: () => { setDraft(k); } })) : []),
    ...(can('studio.build') && can('flows.draft') ? [{ label: c.agent, onSelect: () => { navigate(href('/agents', {})); } }] : []),
    ...(can('studio.chat') && can('flows.draft') ? [{ label: c.flow, onSelect: () => { setDraft('flow'); } }] : []),
    ...(can('studio.chat') ? [{ label: c.flowChat, onSelect: () => { navigate(href('/builder', {})); } }] : []),
    ...(can('lines.bind') ? [{ label: c.line, onSelect: () => { navigate(href('/lines', {})); } }] : []),
  ];
  if (items.length === 0) return null;
  return (
    <>
      <Menu primary text={c.text} label={c.label} items={items} />
      <NewTool taken={taken('tool')} open={tool} onClose={() => { setTool(false); }} />
      {draft && <NewDraft kind={draft} taken={taken(draft)} open onClose={() => { setDraft(null); }} />}
    </>
  );
}

function KillSwitch() {
  const k = messages.kill;
  const query = useKill();
  const [dialog, setDialog] = useState<{ readonly open: boolean; readonly n: number } | null>(null);
  if (query.isError) return <Panel title={k.title}><ErrorState title={k.loadFailed} onRetry={() => { void query.refetch(); }} /></Panel>;
  if (!query.data) return <Panel title={k.title}><SkeletonRows label={k.title} /></Panel>;
  const { on, reasonCode } = query.data;
  const turnOn = !on;
  const action: Action = {
    title: turnOn ? k.titleOn : k.titleOff,
    consequence: turnOn ? k.consequenceOn : k.consequenceOff,
    confirmLabel: turnOn ? k.turnOn : k.turnOff,
    danger: turnOn,
    withReason: true,
    run: async (reason) => messages.done.kill((await request(studioEndpoints.setKill, { body: { on: turnOn, reason_code: reason } })).on),
  };
  const reason = reasonCode === undefined ? '' : (messages.reasons as Readonly<Record<string, string>>)[reasonCode] ?? reasonCode;
  return (
    <div data-testid="wf-kill">
      <Panel
        title={k.title}
        actions={<Pill tone={on ? 'danger' : 'verified'} icon={on ? 'stop' : 'check'}>{on ? k.on : k.off}</Pill>}
      >
        <div className="wf-kill">
          <p>{on ? k.bodyOn(reason) : k.bodyOff} <span className="muted">{k.note}</span></p>
          <Can action="studio.promote">
            <Button variant={turnOn ? 'danger' : 'default'} icon={turnOn ? 'stop' : 'play'} onClick={() => { setDialog((d) => ({ open: true, n: (d?.n ?? 0) + 1 })); }}>{turnOn ? k.turnOn : k.turnOff}</Button>
          </Can>
        </div>
      </Panel>
      {dialog && <ActionDialog key={dialog.n} action={action} open={dialog.open} onClose={() => { setDialog((d) => d && { ...d, open: false }); }} />}
    </div>
  );
}
