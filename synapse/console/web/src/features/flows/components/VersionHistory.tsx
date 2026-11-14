import type { FlowSummary, FlowVersionInfo } from '@/api';
import { Link, Panel, Pill, Table, Tooltip, UntrustedText, flowStateLabel, formatVersion, href, useToast, type Column } from '@/ui';
import { formatWhen, newestFirst, shortSha, stateTone } from '../format';
import { messages } from '../messages';

/** Newest first. The SHA copies on click; the full value is in the tooltip. */
export function VersionHistory({ flow, id }: { readonly flow: FlowSummary; readonly id: string }) {
  const { push } = useToast();
  const copy = (sha: string) => {
    navigator.clipboard.writeText(sha).then(
      () => { push({ tone: 'success', title: messages.history.copied, body: messages.history.copiedBody }); },
      () => { push({ tone: 'danger', title: messages.history.copyFailed, body: messages.history.copyFailedBody }); },
    );
  };

  const columns: readonly Column<FlowVersionInfo>[] = [
    { id: 'version', header: messages.history.version, cell: (v) => <span className="mono" title={v.version}>{formatVersion(v.version)}</span> },
    { id: 'state', header: messages.history.state, cell: (v) => <Pill tone={stateTone[v.state]}>{flowStateLabel(v.state)}</Pill> },
    {
      id: 'sha',
      header: messages.history.sha,
      cell: (v) => (
        <Tooltip text={v.sha256}>
          <button type="button" className="flows-sha mono" aria-label={messages.history.copyLabel(formatVersion(v.version))} onClick={() => { copy(v.sha256); }}>
            {shortSha(v.sha256)}
          </button>
        </Tooltip>
      ),
    },
    { id: 'created', header: messages.history.created, cell: (v) => formatWhen(v.createdAt) },
    { id: 'by', header: messages.history.by, cell: (v) => <span className="flows-nowrap"><UntrustedText text={v.by} /></span> },
    {
      id: 'open',
      header: '',
      cell: (v) => (
        <Link to={`${href('/flows/:name', { name: flow.name })}?version=${encodeURIComponent(v.version)}`} aria-label={messages.history.openLabel(flow.name, formatVersion(v.version))}>
          {messages.history.open}
        </Link>
      ),
    },
  ];

  return (
    <div id={id}>
      <Panel title={messages.history.title(flow.name)} body="flat">
        <Table label={messages.history.label(flow.name)} columns={columns} rows={newestFirst(flow.versions)} getRowId={(v) => v.version} />
      </Panel>
    </div>
  );
}
