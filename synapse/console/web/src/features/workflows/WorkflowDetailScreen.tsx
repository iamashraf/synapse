import { useState } from 'react';
import { isApiError, request } from '@/api';
import { StepUpProvider, roleName, rolesFor, useCan, useMe } from '@/auth';
import { Button, EmptyState, ErrorState, ForbiddenNotice, Link, Menu, PageHeader, Panel, PanelErrorBoundary, Pill, SkeletonRows, Table, Tooltip, UntrustedText, formatVersion, useSlots, href, shortSha, useParams, type Column, type MenuItem } from '@/ui';
import { ActionDialog, type Action } from './ActionDialog';
import { Badges, EnvPills, GateBadge, LiveNote } from './Badges';
import { ChangesPanel, GatePanel, HistoryPanel, ImpactPanel, ProposalNote } from './components/Panels';
import { PlatformControls } from './components/PlatformControls';
import { RedTeamHistory } from './components/RedTeamHistory';
import { DefinitionPanel, FORM_KINDS } from './components/DefinitionPanel';
import { DraftCard } from './components/DraftCard';
import { PerformancePanel } from './components/PerformancePanel';
import { when } from './format';
import { messages } from './messages';
import { usePeople } from '../people/Person';
import { ifMatch, notFound, studioEndpoints, useBlock, useGate, type Detail, type Version } from './queries';
import './workflows.css';

const key = () => ({ 'Idempotency-Key': crypto.randomUUID() });

export default function WorkflowDetailScreen() {
  const { kind, name } = useParams('/workflows/:kind/:name');
  return (
    <StepUpProvider>
      <DetailBody kind={kind} name={name} />
    </StepUpProvider>
  );
}

function DetailBody({ kind, name }: { readonly kind: string; readonly name: string }) {
  const query = useBlock(kind, name);
  const me = useMe();
  const can = useCan();
  const slots = useSlots();
  const [picked, setPicked] = useState<string | null>(null);
  const [seen, setSeen] = useState<ReadonlySet<string>>(new Set());
  const [dialog, setDialog] = useState<{ readonly action: Action; readonly open: boolean; readonly n: number } | null>(null);
  const [unsaved, setUnsaved] = useState(false);
  const back = <Link to="/workflows">{messages.detail.back}</Link>;

  let body;
  if (query.isError) {
    const e = query.error;
    body = isApiError(e) && e.forbidden ? <ForbiddenNotice what={messages.forbiddenWhat} needed={rolesFor('studio.read')} yours={roleName(me.roles)} />
      : notFound(e) ? <EmptyState title={messages.detail.notFound} action={<Link to="/workflows" className="btn sm">{messages.detail.back}</Link>} />
      : <ErrorState title={messages.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>{messages.error.body}</ErrorState>;
  } else if (!query.data) {
    body = <SkeletonRows label={messages.detail.loading} />;
  }
  if (body !== undefined || !query.data) {
    return <><PageHeader back={back} title={<span className="mono">{name}</span>} />{body}</>;
  }

  const d = query.data;
  const versions = [...d.versions.items].reverse();
  const selected = versions.find((v) => v.version === picked) ?? versions.find((v) => v.version === d.test?.version) ?? versions[0];
  const open = (action: Action) => { setDialog((x) => ({ action, open: true, n: (x?.n ?? 0) + 1 })); };
  return (
    <>
      <PageHeader back={back} title={<span className="mono">{name}</span>} status={<><Pill tone="unverified" icon="layers">{messages.kindLabel(kind)}</Pill><EnvPills test={d.test?.version ?? null} live={d.live?.version ?? null} canary={d.canary ?? undefined} /></>}>
        {d.title != null && d.title !== '' && <><UntrustedText text={d.title} />. </>}
        {messages.detail.about[kind]}
        {kind === 'flow' && can('studio.chat') && <> <Link to={href('/builder/flows/:name', { name })}>{messages.detail.editWithAssistant}</Link></>}
      </PageHeader>
      <div className="wf-stack">
        <LiveNote />
        {can('studio.build') && FORM_KINDS.includes(kind) && (
          <PanelErrorBoundary what="the definition"><DefinitionPanel key={`${kind}:${name}`} detail={d} onDirty={setUnsaved} /></PanelErrorBoundary>
        )}
        {kind === 'flow' && (
          <Panel title={messages.definition.title} actions={selected && <span className="sm muted mono">{formatVersion(selected.version)}</span>}>
            {selected && slots.studioFlow
              ? slots.studioFlow(name, selected.version)
              : <p className="muted">{messages.detail.noSteps}</p>}
          </Panel>
        )}
        <div className="wf-grid">
          <PanelErrorBoundary what="the draft"><DraftCard key={d.draft?.rev ?? 0} detail={d} unsaved={unsaved} onPublished={setPicked} /></PanelErrorBoundary>
          <PanelErrorBoundary what="the draft changes">
            <ChangesPanel kind={kind} name={name} live={d.live?.version ?? null} to="draft" hasDraft={d.draft !== null} />
          </PanelErrorBoundary>
        </div>
        <PanelErrorBoundary what="the versions">
          <VersionsPanel detail={d} versions={versions} selected={selected?.version} onSelect={setPicked} seen={seen} onAction={open} />
        </PanelErrorBoundary>
        {selected && <PanelErrorBoundary what="the proposal"><ProposalNote kind={kind} name={name} version={selected.version} /></PanelErrorBoundary>}
        {selected && (
          <div className="wf-grid" data-testid="wf-selected">
            <PanelErrorBoundary what="the gate result"><GatePanel kind={kind} name={name} version={selected.version} live={d.live?.version === selected.version} /></PanelErrorBoundary>
            <PanelErrorBoundary what="the changes">
              <ChangesPanel kind={kind} name={name} live={d.live?.version ?? null} to={selected.version} hasDraft />
            </PanelErrorBoundary>
            {kind === 'agent' && (
              <PanelErrorBoundary what="the specialist impact">
                <ImpactPanel name={name} version={selected.version} opened={seen.has(selected.version)}
                  onOpen={() => { setSeen((s) => new Set([...s, selected.version])); }} />
              </PanelErrorBoundary>
            )}
          </div>
        )}
        {kind === 'agent' && selected && <PanelErrorBoundary what="the red team history"><RedTeamHistory name={name} versions={versions} selected={selected} /></PanelErrorBoundary>}
        {kind === 'agent' && <PanelErrorBoundary what="the platform controls"><PlatformControls name={name} /></PanelErrorBoundary>}
        {kind === 'agent' && <PanelErrorBoundary what="the performance"><PerformancePanel name={name} /></PanelErrorBoundary>}
        <PanelErrorBoundary what="the history"><HistoryPanel kind={kind} name={name} /></PanelErrorBoundary>
      </div>
      {dialog && <ActionDialog key={dialog.n} action={dialog.action} open={dialog.open} onClose={() => { setDialog((x) => x && { ...x, open: false }); }} />}
    </>
  );
}

function VersionsPanel({ detail, versions, selected, onSelect, seen, onAction }: {
  readonly detail: Detail; readonly versions: readonly Version[]; readonly selected: string | undefined;
  readonly onSelect: (v: string) => void; readonly seen: ReadonlySet<string>; readonly onAction: (a: Action) => void;
}) {
  const m = messages.versions;
  const person = usePeople(versions.map((v) => v.createdBy));
  const columns: readonly Column<Version>[] = [
    { id: 'version', header: m.columns.version, cell: (v) => <span className="mono" title={v.version}>{formatVersion(v.version)}</span> },
    { id: 'sha', header: m.columns.sha, cell: (v) => <Tooltip text={v.sha256}><span className="mono" tabIndex={0}>{shortSha(v.sha256)}</span></Tooltip> },
    {
      id: 'state', header: m.columns.state,
      cell: (v) => (
        <span className="wf-badges">
          <Pill tone={messages.stateTone[v.state] ?? 'unverified'}>{messages.states[v.state] ?? v.state}</Pill>
          <Badges disabled={v.disabled} regate={v.regate} />
        </span>
      ),
    },
    { id: 'envs', header: m.columns.envs, cell: (v) => <EnvPills test={detail.test?.version ?? null} live={detail.live?.version ?? null} canary={detail.canary ?? undefined} only={v.version} /> },
    { id: 'gate', header: m.columns.gate, cell: (v) => <GateCell kind={detail.kind} name={detail.name} version={v.version} /> },
    { id: 'by', header: m.columns.by, cell: (v) => <span className="wf-nowrap"><UntrustedText text={person(v.createdBy)} /></span> },
    { id: 'at', header: m.columns.at, cell: (v) => <span className="wf-nowrap">{when(v.createdAt)}</span> },
    { id: 'actions', header: m.columns.actions, cell: (v) => <RowActions detail={detail} version={v} seen={seen} onAction={onAction} /> },
  ];
  return (
    <Panel title={m.title} body="flat" {...(detail.versions.next === null ? {} : { footer: <span className="sm muted">{m.more}</span> })}>
      <Table
        label={m.tableLabel}
        columns={columns}
        rows={versions}
        getRowId={(v) => v.version}
        {...(selected === undefined ? {} : { selectedId: selected })}
        onActivate={(v) => { onSelect(v.version); }}
        rowAttrs={(v) => ({ 'data-testid': `wf-version-${v.version}` })}
        empty={<EmptyState title={m.none} />}
      />
    </Panel>
  );
}

function GateCell({ kind, name, version }: { readonly kind: string; readonly name: string; readonly version: string }) {
  const gate = useGate(kind, name, version);
  if (gate.isPending) return null;
  return <GateBadge status={gate.data?.status ?? null} />;
}

/** One version's next step is a button, the rest are under More. A step the role or state can never allow is hidden; one that cannot run yet says why. */
function RowActions({ detail, version: v, seen, onAction }: { readonly detail: Detail; readonly version: Version; readonly seen: ReadonlySet<string>; readonly onAction: (a: Action) => void }) {
  const can = useCan();
  const gate = useGate(detail.kind, detail.name, v.version);
  const { kind, name } = detail;
  const label = formatVersion(v.version);
  const params = { kind, name, v: v.version };
  const object = `${name} ${label}`;
  const b = messages.blocked;
  const a = messages.actions;
  const c = messages.confirm;
  const done = messages.done;
  const status = gate.data?.status;
  const gateWhy = status === undefined ? b.gateFirst : status !== 'passed' ? b.gateFailed : undefined;
  const candidate = v.state === 'candidate';
  const isLive = v.state === 'active';
  const inTest = detail.test?.version === v.version;
  const liveNow = detail.live === null ? null : formatVersion(detail.live.version);
  const testNow = detail.test === null ? null : formatVersion(detail.test.version);
  const nextLabel = !candidate || gate.isPending ? undefined : status !== 'passed' ? a.gate : !inTest ? a.promoteTest : a.promoteLive;
  const items: MenuItem[] = [];
  const add = (labelText: string, blocked: string | undefined, action: Action, danger = false) => {
    items.push({ label: labelText, blocked, danger, onSelect: () => { onAction(action); } });
  };

  if (can('studio.build') && candidate) {
    add(a.gate, undefined, {
      title: c.gate(object), consequence: c.gateBody(kind), confirmLabel: a.gate,
      run: async () => done.gate(label, (await request(studioEndpoints.runGate, { params, body: { confirm: true } })).status),
    });
    if (!inTest) {
      add(a.promoteTest, gateWhy, {
        title: c.promoteTest(object), consequence: c.promoteTestBody(label, testNow), confirmLabel: a.promoteTest,
        run: async () => { await request(studioEndpoints.promoteTest, { params, headers: ifMatch(v.sha256) }); return done.promoteTest(label); },
      });
    }
  }
  if (can('studio.promote')) {
    const headers = { ...ifMatch(v.sha256), ...key() };
    const goLiveWhy = !inTest ? b.testFirst : gateWhy ?? (kind === 'agent' && !seen.has(v.version) ? b.impactFirst : undefined);
    if (kind === 'agent' && candidate) {
      add(a.split, goLiveWhy, {
        title: c.split(object), consequence: c.splitBody(label, liveNow), confirmLabel: a.split, withShare: true,
        run: async (_reason, share) => { await request(studioEndpoints.promoteCanary, { params, body: { share }, headers: ifMatch(v.sha256) }); return done.split(label, share); },
      });
    }
    if (kind === 'agent' && detail.canary?.version === v.version) {
      add(a.stopSplit, undefined, {
        title: c.stopSplit(object), consequence: c.stopSplitBody, confirmLabel: a.stopSplit,
        run: async () => { await request(studioEndpoints.promoteCanary, { params, body: { share: 0 }, headers: ifMatch(v.sha256) }); return done.stopSplit(label); },
      });
    }
    if (candidate) {
      add(a.promoteLive, goLiveWhy, {
        title: c.promoteLive(object), consequence: c.promoteLiveBody(label, liveNow), confirmLabel: a.promoteLive,
        run: async () => { await request(studioEndpoints.promoteLive, { params, headers }); return done.promoteLive(label); },
      });
    }
    if (isLive) {
      add(a.retire, undefined, {
        title: c.retire(object), consequence: c.retireBody(label), confirmLabel: a.retire, danger: true, withReason: true,
        run: async (reason) => { await request(studioEndpoints.retire, { params, body: { reason_code: reason }, headers: ifMatch(v.sha256) }); return done.retire(label); },
      }, true);
    } else {
      const rollbackHeaders = key();
      add(a.rollback, undefined, {
        title: c.rollback(name, label), consequence: c.rollbackBody(label), confirmLabel: a.rollback,
        run: async () => done.rollback(formatVersion((await request(studioEndpoints.rollback, { params: { kind, name }, body: { to: v.version }, headers: rollbackHeaders })).version)),
      });
    }
  }
  if (can('studio.disable') && candidate) {
    add(a.reject, undefined, {
      title: c.reject(object), consequence: c.rejectBody(label), confirmLabel: a.reject, danger: true, withReason: true,
      run: async (reason) => { await request(studioEndpoints.reject, { params, body: { reason_code: reason }, headers: ifMatch(v.sha256) }); return done.reject(label); },
    }, true);
  }
  if (can('studio.disable') && isLive) {
    add(a.disable, v.disabled ? b.isDisabled : undefined, {
      title: c.disable(object), consequence: c.disableBody(label), confirmLabel: a.disable, danger: true, withReason: true,
      run: async (reason) => { await request(studioEndpoints.disable, { params, body: { reason_code: reason }, headers: ifMatch(v.sha256) }); return done.disable(label); },
    }, true);
  }
  const next = items.find((item) => item.label === nextLabel);
  const rest = items.filter((item) => item !== next);
  return (
    <span className="wf-next">
      {next && <Button onClick={next.onSelect} {...(next.blocked === undefined ? {} : { disabledReason: next.blocked, reasonAs: 'tooltip' as const })}>{next.label}</Button>}
      {rest.length > 0 && <Menu text={messages.versions.moreText} label={messages.versions.moreActions(label)} items={rest} />}
    </span>
  );
}
