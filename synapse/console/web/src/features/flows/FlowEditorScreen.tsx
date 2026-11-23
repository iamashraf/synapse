import { useState } from 'react';
import { isApiError, type FlowVersionInfo } from '@/api';
import { roleName, rolesFor, useCan, useMe } from '@/auth';
import { Button, ConfirmDialog, EmptyState, ErrorState, ForbiddenNotice, Field, Icon, Link, Pill, Segmented, Select, SkeletonRows, Tooltip, flowStateLabel, formatVersion, useParams, useRouter } from '@/ui';
import { PublishControls } from './components/PublishControls';
import { VersionDiff } from './components/VersionDiff';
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
/** The page address for a version and a view; the Editor view is the default and stays out of the URL. */
const addressOf = (path: string, version: string, view: EditorView) => `${path}?version=${encodeURIComponent(version)}${view === 'editor' ? '' : `&view=${view}`}`;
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
  const [compare, setCompare] = useState('');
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
  const allowed = can('flows.draft', flow);
  const editable = isLatest && allowed;
  const open = (next: string) => {
    leave(() => {
      setChosen(next);
      navigate(addressOf(path, next, view), { replace: true });
    });
  };
  // A saved draft is a new version: edits are clean now, so open it without asking.
  const saved = (next: string) => {
    setDirty(false);
    setChosen(next);
    navigate(addressOf(path, next, view), { replace: true });
  };
  // Another save made a newer version: refresh the list, then open the newest (this asks before discarding edits).
  const reload = async () => {
    const fresh = await query.refetch();
    const newest = newestFirst(fresh.data?.items.find((item) => item.name === name)?.versions ?? [])[0]?.version;
    if (newest !== undefined) open(newest);
  };
  const reason = allowed ? messages.editor.readOnly.notLatest : messages.editor.readOnly.noPermission(rolesFor('flows.draft'));
  const switchView = (next: EditorView) => { setView(next); navigate(addressOf(path, version, next), { replace: true }); };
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
      <span className="flows-editor-saved">{messages.editor.bar.saved(savedWhen(info.createdAt))}</span>
      <Segmented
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
      <PublishControls key={version} flow={name} info={info} dirty={dirty} />
    </>
  );
  const changes = (
    <>
      {flow.versions.length > 1 && (
        <Field label={messages.diff.compare}>
          {(control) => (
            <Select {...control} value={compare === version ? '' : compare} onChange={(event) => { setCompare(event.target.value); }}>
              <option value="">{messages.diff.none}</option>
              {newestFirst(flow.versions).filter((v) => v.version !== version).map((v) => (
                <option key={v.version} value={v.version}>{formatVersion(v.version)}</option>
              ))}
            </Select>
          )}
        </Field>
      )}
      {compare !== '' && compare !== version && flow.versions.some((v) => v.version === compare) && <VersionDiff flow={name} from={compare} to={version} />}
    </>
  );
  return (
    <div className="flows-editor">
      <FlowEditable flow={name} version={version} view={view} barStart={start} barEnd={end} changes={changes} onDirtyChange={setDirty} onSaved={saved} onReload={reload} readOnlyReason={editable ? undefined : reason} />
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
