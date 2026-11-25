import { useState } from 'react';
import { isApiError, type FlowVersionInfo } from '@/api';
import { roleName, rolesFor, useCan, useMe } from '@/auth';
import { Button, ConfirmDialog, EmptyState, ErrorState, ForbiddenNotice, Icon, Link, Pill, TabBar, Select, SkeletonRows, Tooltip, flowStateLabel, formatVersion, useParams, useRouter } from '@/ui';
import { PublishControls } from './components/PublishControls';
import { VersionsView } from './components/VersionsView';
import type { EditorView } from './editor/EditorBar';
import { FlowEditable } from './editor/FlowEditable';
import { newestFirst, savedWhen, shortSha, stateTone } from './format';
import { messages } from './messages';
import { useFlows } from './queries';
import './FlowEditorScreen.css';

const fromUrl = () => new URLSearchParams(window.location.search).get('version');
const viewFromUrl = (): EditorView => {
  const view = new URLSearchParams(window.location.search).get('view');
  return view === 'changes' || view === 'versions' ? view : 'editor';
};
const compareFromUrl = () => new URLSearchParams(window.location.search).get('compare') ?? '';
/** The page address for a version and a view; the Editor view is the default and stays out of the URL. Changes adds what it compares with. */
const addressOf = (path: string, version: string, view: EditorView, compare = '') =>
  `${path}?version=${encodeURIComponent(version)}${view === 'editor' ? '' : `&view=${view}`}${view === 'changes' && compare !== '' ? `&compare=${encodeURIComponent(compare)}` : ''}`;
export type { EditorView };

/** The active version, else the newest. */
const defaultVersion = (versions: readonly FlowVersionInfo[], active: string | null) => active ?? newestFirst(versions)[0]?.version ?? null;

/** /flows/:name. Read only for now; the name stays so the draft editor can take it over. */
export default function FlowEditorScreen() {
  const { name } = useParams('/flows/:name');
  const { navigate, path } = useRouter();
  const me = useMe();
  const query = useFlows();
  const can = useCan();
  const [chosen, setChosen] = useState(fromUrl);
  const [dirty, setDirty] = useState(false);
  const [view, setView] = useState(viewFromUrl);
  const [compare, setCompare] = useState(compareFromUrl);
  // After a refused save: the newest version, which Changes shows against the open one while the edits stay put.
  const [newer, setNewer] = useState<string | null>(null);
  // What the user asked for while edits are unsaved; it runs once they confirm.
  const [pending, setPending] = useState<(() => void) | null>(null);
  const leave = (action: () => void) => { if (dirty) setPending(() => action); else action(); };

  const back = (
    <Link to="/flows" className="btn icon quiet flows-editor-back" onClick={(event) => { if (dirty) { event.preventDefault(); leave(() => { navigate('/flows'); }); } }}>
      <Icon name="chevron-right" />
      <span className="sr">{messages.editor.back}</span>
    </Link>
  );

  const flow = query.data?.items.find((item) => item.name === name);
  if (query.isError) {
    const error = query.error;
    if (isApiError(error) && error.forbidden) return <ForbiddenNotice what={messages.editor.forbiddenWhat} needed={rolesFor('flows.read')} yours={roleName(me.role)} />;
    return (
      <ErrorState title={messages.editor.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(error) ? error.ref : undefined}>
        {messages.editor.error.body}
      </ErrorState>
    );
  }
  if (!query.data) return <SkeletonRows label={messages.editor.loading} />;
  const version = chosen ?? (flow ? defaultVersion(flow.versions, flow.active) : null);
  const info = flow?.versions.find((v) => v.version === version);
  if (!flow || !version || !info) {
    return (
      <>
        {back}
        <EmptyState title={flow && version ? messages.editor.notFound(formatVersion(version)) : messages.editor.noVersions.title}>
          {flow && version ? undefined : messages.editor.noVersions.body}
        </EmptyState>
      </>
    );
  }

  const latest = newestFirst(flow.versions)[0]?.version;
  const isLatest = latest === version;
  // What Changes compares `shown` with is always older than it: the asked-for version if it is, else the one just before. None when there is no older version.
  const compareFor = (shown: string, asked: string) => {
    const older = newestFirst(flow.versions).filter((v) => v.version.localeCompare(shown, 'en', { numeric: true }) < 0);
    return older.find((v) => v.version === asked)?.version ?? older[0]?.version ?? '';
  };
  // ?compare= names a version newer than the open one: swap, so Changes still reads from the older to the newer.
  const swapped = view === 'changes' && compare !== '' && compare.localeCompare(version, 'en', { numeric: true }) > 0 && flow.versions.some((v) => v.version === compare) ? compare : null;
  const toNewer = newer ?? swapped;
  const shown = toNewer ?? version;
  const from = compareFor(shown, toNewer === null ? compare : swapped !== null && newer === null ? version : compare || version);
  const allowed = can('flows.draft', flow);
  // Edits in hand keep Save even when a list refetch shows a newer version: the save then answers with the conflict.
  const editable = allowed && (isLatest || dirty);
  const open = (next: string) => {
    leave(() => {
      setChosen(next);
      setCompare('');
      setNewer(null);
      navigate(addressOf(path, next, view, compareFor(next, '')), { replace: true });
    });
  };
  // From the Versions view: show the version in the editor (or its changes), asking before edits are discarded.
  const show = (next: string, to: EditorView) => {
    if (next === version) { switchView(to); return; }
    leave(() => {
      setChosen(next);
      setCompare('');
      setNewer(null);
      setView(to);
      navigate(addressOf(path, next, to, compareFor(next, '')), { replace: true });
    });
  };
  // A saved draft is a new version: edits are clean now, so open it without asking. After "Save mine" it opens on Changes from the newest version it was saved on top of.
  const saved = (next: string, compareWith?: string) => {
    const to: EditorView = compareWith === undefined ? view : 'changes';
    setDirty(false);
    setChosen(next);
    setCompare(compareWith ?? '');
    setNewer(null);
    setView(to);
    navigate(addressOf(path, next, to, compareWith ?? compareFor(next, '')), { replace: true });
  };
  // A save was refused: show what the newest version changed, keeping the edits (the editor stays mounted).
  const compareNewest = (newest: string) => { setNewer(newest); setCompare(version); setView('changes'); navigate(addressOf(path, version, 'changes', version), { replace: true }); };
  const switchView = (next: EditorView) => { setNewer(null); setView(next); navigate(addressOf(path, version, next, from), { replace: true }); };
  const reason = allowed ? messages.editor.readOnly.notLatest : messages.editor.readOnly.noPermission(rolesFor('flows.draft'));

  const start = (
    <>
      {back}
      <span className="flows-bar-crumb">{messages.editor.bar.flows} /</span>
      {flow.description === '' ? <h1 title={name}>{name}</h1> : <Tooltip text={flow.description}><h1 tabIndex={0} title={name}>{name}</h1></Tooltip>}
      <Select
        value={version}
        aria-label={messages.editor.versionLabel}
        onChange={(event) => { open(event.target.value); }}
      >
        {newestFirst(flow.versions).map((v) => (
          <option key={v.version} value={v.version}>{formatVersion(v.version)}{v.version === flow.active ? ` (${flowStateLabel('active')})` : ''}</option>
        ))}
      </Select>
      <Pill tone={stateTone[info.state]}>{flowStateLabel(info.state)}</Pill>
      <Tooltip text={messages.editor.sha(info.sha256)}>
        <span className="mono flows-editor-sha" tabIndex={0}>{shortSha(info.sha256)}</span>
      </Tooltip>
      {!dirty && <span className="flows-editor-saved">{messages.editor.bar.saved(savedWhen(info.createdAt))}</span>}
      <TabBar
        label={messages.editor.bar.view.label}
        value={view}
        onChange={switchView}
        options={[
          { value: 'editor', label: messages.editor.bar.view.editor },
          { value: 'changes', label: messages.editor.bar.view.changes },
          { value: 'versions', label: messages.editor.bar.view.versions },
        ]}
      />
    </>
  );
  const end = (
    <>
      {!editable && allowed && latest !== undefined && <Button variant="quiet" onClick={() => { open(latest); }}>{messages.editor.readOnly.openLatest(formatVersion(latest))}</Button>}
      {!editable && <Tooltip text={reason}><span tabIndex={0}><Pill tone="locked">{messages.editor.bar.readOnlyPill}</Pill></span></Tooltip>}
      <PublishControls key={version} flow={name} summary={flow} info={info} dirty={dirty} />
    </>
  );
  const changes = {
    from,
    to: toNewer ?? undefined,
    versions: flow.versions,
    onFrom: (next: string) => { setCompare(next); navigate(addressOf(path, version, 'changes', next), { replace: true }); },
    foot: toNewer === null ? <PublishControls key={version} flow={name} summary={flow} info={info} dirty={dirty} /> : null,
  };
  const versionsView = <VersionsView flow={flow} version={version} dirty={dirty} onOpen={(next) => { show(next, 'editor'); }} onReview={(next) => { show(next, 'changes'); }} />;
  return (
    <div className="flows-editor">
      <FlowEditable flow={name} version={version} view={view} barStart={start} barEnd={end} changes={view === 'changes' ? changes : undefined} versions={versionsView} onDirtyChange={setDirty} onSaved={saved} onCompareNewest={compareNewest} readOnlyReason={editable ? undefined : reason} />
      <ConfirmDialog
        open={pending !== null}
        title={messages.editor.leave.title}
        consequence={messages.editor.leave.consequence}
        confirmLabel={messages.editor.leave.confirm}
        tone="danger"
        onConfirm={() => { const run = pending; setPending(null); setDirty(false); run?.(); }}
        onCancel={() => { setPending(null); }}
      />
    </div>
  );
}
