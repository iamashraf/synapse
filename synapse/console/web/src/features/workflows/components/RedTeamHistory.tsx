import { useMemo } from 'react';
import { Button, ErrorState, Panel, Pill, SkeletonRows, Table, UntrustedText, formatVersion, type Column } from '@/ui';
import { when } from '../format';
import { messages } from '../messages';
import { notFound, useGate, useRedCompare, type RedRow, type Version } from '../queries';
import { redTeamReport } from './redHistory';
import { redTeamSummary } from './Panels';

const SHOWN = 8;
const rowsOf = (data: ReturnType<typeof useGate>['data']): readonly RedRow[] => data?.report.redTeam ?? [];

/** One version's line in the history: its red team result, read from its stored gate. */
function Result({ name, v }: { readonly name: string; readonly v: string }) {
  const gate = useGate('agent', name, v);
  if (gate.isPending) return <span className="muted">…</span>;
  const rows = rowsOf(gate.data);
  if (rows.length === 0) return <span className="muted">{messages.redHistory.notRun}</span>;
  const s = redTeamSummary(rows, gate.data?.report.redTeamBlocked);
  return <Pill tone={s.tone}>{messages.gate.redTeam.pill(s.held, s.total, s.trials, gate.data?.report.redTeamRun?.guards === true)}</Pill>;
}

function Ids({ label, ids }: { readonly label: string; readonly ids: readonly string[] }) {
  return (
    <li>
      <b>{label}</b>: {ids.length === 0 ? <span className="muted">{messages.redHistory.nothing}</span> : ids.map((id, i) => <span key={id}>{i > 0 && ', '}<UntrustedText text={id} /></span>)}
    </li>
  );
}

/** The red team results of the agent's versions, and the selected version set against its parent, with a plain-text report to download. */
export function RedTeamHistory({ name, versions, selected }: { readonly name: string; readonly versions: readonly Version[]; readonly selected: Version }) {
  const h = messages.redHistory;
  const shown = useMemo(() => [...versions].sort((a, b) => b.createdAt.localeCompare(a.createdAt)).slice(0, SHOWN), [versions]);
  const mine = useGate('agent', name, selected.version);
  const rows = rowsOf(mine.data);
  const cmp = useRedCompare(name, selected.version, selected.parent !== undefined && rows.length > 0);
  const diff = cmp.data;
  const columns: readonly Column<Version>[] = [
    { id: 'version', header: h.columns.version, cell: (r) => <span className="mono">{formatVersion(r.version)}</span> },
    { id: 'result', header: h.columns.result, cell: (r) => <Result name={name} v={r.version} /> },
    { id: 'ran', header: h.columns.ran, cell: (r) => <span className="wf-nowrap">{when(r.createdAt)}</span> },
  ];
  const download = () => {
    const parent = selected.parent === undefined || diff === undefined ? undefined : { version: formatVersion(selected.parent), compare: diff };
    const url = URL.createObjectURL(new Blob([redTeamReport(name, formatVersion(selected.version), rows, mine.data?.report.redTeamRun?.guards === true, parent)], { type: 'text/markdown' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = h.exportName(name, selected.version);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(url); }); // the browser starts the download after click returns
  };
  let compare;
  if (mine.isError && !notFound(mine.error)) compare = <ErrorState title={messages.gate.loadFailed} onRetry={() => { void mine.refetch(); }} />;
  else if (mine.isPending) compare = <SkeletonRows label={h.title} />;
  else if (rows.length === 0) compare = <p className="muted">{h.none}</p>;
  else if (selected.parent === undefined) compare = <p className="muted">{h.noParent}</p>;
  else if (cmp.isError) compare = <ErrorState title={messages.gate.loadFailed} onRetry={() => { void cmp.refetch(); }} />;
  else if (diff === undefined) compare = <SkeletonRows label={h.title} />;
  else {
    compare = (
      <>
        <h4 className="wf-h">{h.vs(formatVersion(selected.version), formatVersion(selected.parent))}</h4>
        <ul className="wf-changes" data-testid="wf-red-compare">
          <Ids label={h.newlyBreached} ids={diff.newlyBreached} />
          <Ids label={h.newlyHeld} ids={diff.newlyHeld} />
          <Ids label={h.unchanged} ids={diff.unchanged} />
          <Ids label={h.added} ids={diff.added} />
          <Ids label={h.removed} ids={diff.removed} />
        </ul>
      </>
    );
  }
  return (
    <Panel title={h.title} actions={rows.length > 0 ? <Button size="sm" icon="file" onClick={download}>{h.export}</Button> : undefined}>
      <div className="wf-card">
        <p className="sm muted">{h.intro}</p>
        <Table label={h.title} columns={columns} rows={shown} getRowId={(r) => r.version} empty={<p className="wf-pad muted">{h.none}</p>} />
        {compare}
      </div>
    </Panel>
  );
}
