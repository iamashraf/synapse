import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, request, type FlowSummary, type FlowVersionInfo } from '@/api';
import { useCan } from '@/auth';
import { Banner, Button, ConfirmDialog, IdText, Pill, Table, UntrustedText, flowStateLabel, formatVersion, type Column } from '@/ui';
import { formatWhen, latestVersion, newestFirst, stateTone } from '../format';
import { saveProblem, type SaveProblem } from '../editor/saveProblem';
import { messages } from '../messages';
import './Views.css';

const m = messages.versions;

interface Props {
  readonly flow: FlowSummary;
  /** The open version. */
  readonly version: string;
  /** Unsaved edits: a roll back would not include them, so it waits. */
  readonly dirty: boolean;
  readonly onOpen: (version: string) => void;
  /** Open Changes for this draft. */
  readonly onReview: (version: string) => void;
}

/** Every version of a flow, newest first, with the phone numbers each one serves, and Roll back. Replaces the stage. */
export function VersionsView({ flow, version, dirty, onOpen, onReview }: Props) {
  const can = useCan();
  const queryClient = useQueryClient();
  const lines = useQuery({ ...apiQuery(endpoints.lines), enabled: can('lines.read') }).data;
  const latest = latestVersion(flow);
  const [target, setTarget] = useState<string | null>(null);
  const [problem, setProblem] = useState<SaveProblem | null>(null);
  const label = (id: string) => lines?.items.find((l) => l.id === id)?.label ?? id;
  const close = () => { setTarget(null); setProblem(null); };
  // The old version's steps become the newest draft, built on the latest version like any save.
  const rollBack = useMutation({
    mutationFn: async (from: string) => {
      if (latest === undefined) throw new Error('no versions');
      const old = await request(endpoints.flowVersion, { params: { name: flow.name, version: from } });
      return request(endpoints.createDraft, {
        params: { name: flow.name },
        body: { graph: old.graph, ...(old.layout ? { layout: old.layout } : {}), base: { version: latest.version, sha256: latest.sha256 } },
      });
    },
    onSuccess: async (ack) => {
      await queryClient.invalidateQueries({ queryKey: apiQuery(endpoints.flows).queryKey });
      close();
      onOpen(ack.version);
    },
    onError: (error) => { setProblem(saveProblem(error)); },
  });
  const phones = (v: FlowVersionInfo) => {
    if (flow.bindings === undefined) return <span className="hint">{m.notListed}</span>;
    const mine = flow.bindings.filter((b) => b.version === v.version);
    if (mine.length === 0) return <span className="hint">{m.none}</span>;
    return <span className="flows-versions-phones">{mine.map((b) => <UntrustedText key={b.line} text={m.phone(label(b.line), b.testOnly)} />)}</span>;
  };
  const columns: readonly Column<FlowVersionInfo>[] = [
    { id: 'version', header: m.columns.version, cell: (v) => <b className="mono">{formatVersion(v.version)}</b> },
    { id: 'state', header: m.columns.state, cell: (v) => <Pill tone={stateTone[v.state]}>{flowStateLabel(v.state)}</Pill> },
    { id: 'saved', header: m.columns.saved, cell: (v) => formatWhen(v.createdAt) },
    { id: 'by', header: m.columns.by, cell: (v) => <span className="flows-nowrap"><UntrustedText text={v.by} /></span> },
    { id: 'phones', header: m.columns.phones, cell: phones },
    {
      id: 'actions',
      header: '',
      cell: (v) => (
        <span className="flows-versions-actions">
          <Button size="sm" onClick={() => { onOpen(v.version); }}>{m.open}</Button>
          {v.state === 'candidate' && <Button size="sm" onClick={() => { onReview(v.version); }}>{m.review}</Button>}
          {can('flows.draft', flow) && v.version !== latest?.version && v.state !== 'rejected' && (
            <Button size="sm" {...(dirty ? { disabledReason: m.unsaved, reasonAs: 'tooltip' as const } : {})} onClick={() => { rollBack.reset(); setProblem(null); setTarget(v.version); }}>{m.rollBack}</Button>
          )}
        </span>
      ),
    },
  ];
  const named = target === null ? '' : formatVersion(target);
  return (
    <div className="flows-versions">
      <div className="flows-versions-head"><h2>{m.title(flow.name)}</h2></div>
      <Table label={m.label(flow.name)} columns={columns} rows={newestFirst(flow.versions)} getRowId={(v) => v.version} selectedId={version} />
      <p className="hint">{m.note}</p>
      <ConfirmDialog
        open={target !== null}
        title={m.rollBackTitle(named)}
        consequence={m.rollBackBody(named)}
        confirmLabel={m.rollBackConfirm(named)}
        busy={rollBack.isPending}
        problem={problem && (
          <Banner tone="danger" title={problem.title}>
            {problem.body}
            {problem.ref !== undefined && <> {messages.editor.save.reference} <IdText value={problem.ref} label="reference" copy /></>}
          </Banner>
        )}
        onConfirm={() => { if (target !== null) rollBack.mutate(target); }}
        onCancel={close}
      />
    </div>
  );
}
