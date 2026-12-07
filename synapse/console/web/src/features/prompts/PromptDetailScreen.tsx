import { useState } from 'react';
import { isApiError } from '@/api';
import { StepUpProvider, roleName, rolesFor, useCan, useMe } from '@/auth';
import { agentLabel, Banner, Button, EmptyState, ErrorState, ForbiddenNotice, Link, PageHeader, Panel, PanelErrorBoundary, Pill, SkeletonRows, Table, formatVersion, useParams, type Column } from '@/ui';
import { ReleaseDialog, type ReleaseKind } from './actions';
import { messages } from './messages';
import { AboutPanel, BeforeAfterPanel, DiffPanel, EvidencePanel, FeedbackPanel, GateChips, ReleasesPanel, when } from './panels';
import { Flags } from './PromptsScreen';
import { useAgent, type Detail, type Version } from './queries';
import './prompts.css';

export default function PromptDetailScreen() {
  const { agent } = useParams('/prompts/:agent');
  return (
    <StepUpProvider>
      <DetailBody agent={agent} />
    </StepUpProvider>
  );
}

function DetailBody({ agent }: { readonly agent: string }) {
  const query = useAgent(agent);
  const me = useMe();
  const [picked, setPicked] = useState<string | null>(null);
  const [awaiting, setAwaiting] = useState<string | null>(null);
  const back = <Link to="/prompts">{messages.detail.back}</Link>;
  const title = <span className="mono" title={agent}>{agentLabel(agent)}</span>;

  if (!query.data) {
    const e = query.error;
    const body = !query.isError ? <SkeletonRows label={messages.detail.loading} />
      : isApiError(e) && e.forbidden ? <ForbiddenNotice what={messages.forbiddenWhat} needed={rolesFor('prompts.read')} yours={roleName(me.role)} />
      : isApiError(e) && e.status === 404 ? <EmptyState title={messages.detail.notFound} action={<Link to="/prompts" className="btn sm">{messages.detail.back}</Link>} />
      : <ErrorState title={messages.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(e) ? e.ref : undefined}>{messages.error.body}</ErrorState>;
    return <><PageHeader back={back} title={title} />{body}</>;
  }

  const d = query.data;
  const selected = d.versions.find((v) => v.version === picked) ?? d.versions[0];
  return (
    <>
      <PageHeader back={back} title={title} status={<Flags pending={d.pendingRollout} safety={d.versions.some((v) => v.safetyCritical)} />}>
        {messages.intro}
      </PageHeader>
      <div className="prompts-stack">
        <RolloutStrip detail={d} />
        <PanelErrorBoundary what="the versions">
          <VersionsPanel versions={d.versions} selected={selected?.version} onSelect={(v) => { setPicked(v); setAwaiting(null); }} />
        </PanelErrorBoundary>
        {selected && (
          <div className="prompts-grid" data-testid="prompts-selected">
            <PanelErrorBoundary what="the version">
              <AboutPanel version={selected} actions={<ReleaseActions detail={d} version={selected} onAwaiting={() => { setAwaiting(selected.version); }} />} />
            </PanelErrorBoundary>
            <PanelErrorBoundary what="the evidence"><EvidencePanel version={selected} status={d.evidence} /></PanelErrorBoundary>
            <PanelErrorBoundary what="the feedback"><FeedbackPanel agent={d.agent} version={selected} /></PanelErrorBoundary>
          </div>
        )}
        {selected && <PanelErrorBoundary what="the before and after"><BeforeAfterPanel version={selected} /></PanelErrorBoundary>}
        {selected && <ApprovalNote agent={d.agent} version={selected} justAsked={awaiting === selected.version} />}
        {selected && <PanelErrorBoundary what="the comparison"><DiffPanel key={selected.version} agent={d.agent} versions={d.versions} selected={selected} /></PanelErrorBoundary>}
        <PanelErrorBoundary what="the release history"><ReleasesPanel releases={d.releases} /></PanelErrorBoundary>
      </div>
    </>
  );
}

/** What the registry holds against what calls run, and why they can differ. */
function RolloutStrip({ detail: d }: { readonly detail: Detail }) {
  const t = messages.detail;
  const active = d.active === null ? messages.none : formatVersion(d.active);
  return (
    <>
      <p className="prompts-strip" data-testid="prompts-strip">
        {d.running === null ? <>{t.stripActive(active)} · <span className="muted">{t.runningUnknown}</span></> : t.strip(active, formatVersion(d.running))}
      </p>
      {d.pendingRollout === true && <Banner tone="warning" title={t.pendingTitle}>{t.pendingBody}</Banner>}
      {d.health !== 'ok' && <Banner tone="warning" title={t.health}>{t.healthBody(d.health)}</Banner>}
      {!d.writable && <Banner tone="warning" title={messages.readOnly}>{messages.readOnlyBody}</Banner>}
    </>
  );
}

function VersionsPanel({ versions, selected, onSelect }: {
  readonly versions: readonly Version[]; readonly selected: string | undefined; readonly onSelect: (v: string) => void;
}) {
  const m = messages.versions;
  const notRecorded = <span className="muted">{m.notRecorded}</span>;
  const columns: readonly Column<Version>[] = [
    { id: 'version', header: m.columns.version, cell: (v) => <span className="mono" title={v.version}>{formatVersion(v.version)}</span> },
    {
      id: 'state', header: m.columns.state,
      cell: (v) => (
        <span className="prompts-chips">
          <Pill tone={messages.stateTone[v.state] ?? 'unverified'}>{messages.states[v.state] ?? v.state}</Pill>
          {v.safetyCritical && <Pill tone="locked" icon="lock">{messages.safety}</Pill>}
        </span>
      ),
    },
    { id: 'parent', header: m.columns.parent, cell: (v) => (v.parent === null ? <span className="muted">{messages.none}</span> : <span className="mono">{formatVersion(v.parent)}</span>) },
    { id: 'created', header: m.columns.created, cell: (v) => <span className="prompts-nowrap">{when(v.createdAt)}</span> },
    {
      id: 'changed', header: m.columns.changed,
      cell: (v) => <span className="prompts-nowrap">{when(v.changedAt)} {v.changedBy === null ? notRecorded : <span className="muted">{m.by(v.changedBy)}</span>}</span>,
    },
    { id: 'tokens', header: m.columns.tokens, align: 'end', cell: (v) => (v.tokenCount === null ? <span className="muted">{messages.none}</span> : <span className="num">{v.tokenCount.toLocaleString()}</span>) },
    { id: 'gate', header: m.columns.gate, cell: (v) => <GateChips gate={v.gate} /> },
  ];
  return (
    <Panel title={m.title} body="flat">
      <Table
        label={m.tableLabel}
        columns={columns}
        rows={versions}
        getRowId={(v) => v.version}
        {...(selected === undefined ? {} : { selectedId: selected })}
        onActivate={(v) => { onSelect(v.version); }}
        rowAttrs={(v) => ({ 'data-testid': `prompts-version-${v.version}` })}
        empty={<EmptyState title={messages.none} />}
      />
    </Panel>
  );
}

/** The release buttons for one version: hidden without prompts.release, disabled with the reason when the state does not allow them. */
function ReleaseActions({ detail: d, version: v, onAwaiting }: { readonly detail: Detail; readonly version: Version; readonly onAwaiting: () => void }) {
  const can = useCan();
  const [dialog, setDialog] = useState<{ readonly kind: ReleaseKind; readonly open: boolean; readonly n: number } | null>(null);
  if (!can('prompts.release')) return null;
  const p = messages.promote;
  const show = (kind: ReleaseKind) => { setDialog((x) => ({ kind, open: true, n: (x?.n ?? 0) + 1 })); };
  const readOnly = d.writable ? undefined : messages.readOnly;
  let button = null;
  if (v.state === 'candidate' && v.promote !== null) {
    const asked = v.approval !== null && v.approval.requestedBy.length > 0;
    const kind: ReleaseKind = v.approval === null ? 'promote' : asked && !v.approval.mine ? 'approve' : 'request';
    const why = readOnly ?? (!v.promote.ok ? (v.promote.reason ?? messages.problem.gate) : v.approval?.mine === true ? p.mineReason : undefined);
    button = (
      <Button size="sm" variant="primary" onClick={() => { show(kind); }} {...(why === undefined ? {} : { disabledReason: why })}>
        {kind === 'approve' ? p.approve : kind === 'request' ? p.request : p.label}
      </Button>
    );
  } else if (v.state === 'active') {
    const why = readOnly ?? (d.rollback.ok ? undefined : (d.rollback.reason ?? messages.none));
    button = <Button size="sm" variant="danger" icon="undo" onClick={() => { show('rollback'); }} {...(why === undefined ? {} : { disabledReason: why })}>{messages.rollback.label}</Button>;
  }
  if (button === null) return null;
  return (
    <>
      {button}
      {dialog && <ReleaseDialog key={dialog.n} kind={dialog.kind} detail={d} version={v} open={dialog.open} onAwaiting={onAwaiting} onClose={() => { setDialog((x) => x && { ...x, open: false }); }} />}
    </>
  );
}

/** Under the version: why a release is blocked (the gate command a person runs) and the second-person state. */
function ApprovalNote({ agent, version: v, justAsked }: { readonly agent: string; readonly version: Version; readonly justAsked: boolean }) {
  const p = messages.promote;
  const requested = v.approval?.requestedBy ?? [];
  const noGate = v.state === 'candidate' && v.promote !== null && !v.promote.ok;
  if (!noGate && requested.length === 0 && !justAsked) return null;
  return (
    <div className="prompts-stack" data-testid="prompts-approval">
      {(justAsked || requested.length > 0) && (
        <Banner tone="unverified" title={p.awaiting}>{requested.length > 0 ? p.requestedBy(requested.join(', ')) : null}</Banner>
      )}
      {noGate && (
        <p className="prompts-note sm">
          {v.promote?.reason} {p.noGateHint} <code className="mono prompts-cmd">{p.noGateCommand(agent, v.version)}</code>
        </p>
      )}
    </div>
  );
}
