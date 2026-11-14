import { useState } from 'react';
import { isApiError, type FlowVersionInfo } from '@/api';
import { useCan, useMe } from '@/auth';
import { Button, ConfirmDialog, EmptyState, ErrorState, ForbiddenState, Field, Icon, Link, PageHeader, Pill, Select, SkeletonRows, Tooltip, useParams, useRouter } from '@/ui';
import { FlowReadOnly } from './canvas';
import { FlowEditable } from './editor/FlowEditable';
import { newestFirst, shortSha, stateTone } from './format';
import { messages } from './messages';
import { useFlows } from './queries';
import './FlowEditorScreen.css';

const fromUrl = () => new URLSearchParams(window.location.search).get('version');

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
  // What the user asked for while edits are unsaved; it runs once they confirm.
  const [pending, setPending] = useState<(() => void) | null>(null);
  const leave = (action: () => void) => { if (dirty) setPending(() => action); else action(); };

  const back = (
    <Link to="/flows" className="flows-editor-back" onClick={(event) => { if (dirty) { event.preventDefault(); leave(() => { navigate('/flows'); }); } }}>
      <Icon name="chevron-right" size="sm" />
      {messages.editor.back}
    </Link>
  );

  const flow = query.data?.items.find((item) => item.name === name);
  if (query.isError) {
    const error = query.error;
    if (isApiError(error) && error.forbidden) return <ForbiddenState>{messages.editor.forbidden(me.role)}</ForbiddenState>;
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
        <EmptyState title={flow && version ? messages.editor.notFound(version) : messages.editor.noVersions.title}>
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
      navigate(`${path}?version=${encodeURIComponent(next)}`, { replace: true });
    });
  };
  const reason = allowed ? messages.editor.readOnly.notLatest : messages.editor.readOnly.noPermission;
  return (
    <div className="flows-editor">
      {back}
      <PageHeader
        title={name}
        actions={
          <>
            <Field label={messages.editor.version}>
              {(control) => (
                <Select
                  {...control}
                  value={version}
                  aria-label={messages.editor.versionLabel}
                  onChange={(event) => { open(event.target.value); }}
                >
                  {newestFirst(flow.versions).map((v) => (
                    <option key={v.version} value={v.version}>{v.version}{v.version === flow.active ? ` (${messages.state.active})` : ''}</option>
                  ))}
                </Select>
              )}
            </Field>
            <Pill tone={stateTone[info.state]}>{messages.state[info.state]}</Pill>
            <Tooltip text={messages.editor.sha(info.sha256)}>
              <span className="mono flows-editor-sha" tabIndex={0}>{shortSha(info.sha256)}</span>
            </Tooltip>
          </>
        }
      >
        {flow.description}
      </PageHeader>
      {editable ? (
        <FlowEditable flow={name} version={version} onDirtyChange={setDirty} />
      ) : (
        <>
          <p className="flows-editor-reason">
            {reason}
            {allowed && latest !== undefined && (
              <Button variant="quiet" onClick={() => { open(latest); }}>{messages.editor.readOnly.openLatest(latest)}</Button>
            )}
          </p>
          <div className="flows-editor-stage">
            <FlowReadOnly flow={name} version={version} currentStep={null} path={[]} />
          </div>
        </>
      )}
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
