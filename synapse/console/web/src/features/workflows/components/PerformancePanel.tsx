import { useMutation } from '@tanstack/react-query';
import { request } from '@/api';
import { useCan } from '@/auth';
import { Button, ErrorState, Panel, Pill, SkeletonRows, Table, formatVersion, type Column } from '@/ui';
import { messages } from '../messages';
import { Problem } from '../Problem';
import { proposeEndpoint, usePerformance, type Performance } from '../queries';

type Version = Performance['versions'][number];
type Row = Version['measures'][number];
const m = messages.performance;
const SHARES = ['task_success', 'output_quality', 'tool_failure', 'recovery_rate', 'loop_rate', 'human_escalation', 'guardrail_violations'];

function show(id: string, v: number | null): string {
  if (v === null) return m.none;
  if (SHARES.includes(id)) return `${String(Math.round(v * 100))}%`;
  if (id === 'cost_per_call') return `$${v.toFixed(4)}`;
  if (id === 'latency_p95') return `${v.toFixed(1)} s`;
  return String(Math.round(v));
}

/** Every measure per version of one agent, against the live version's targets. Judged ones are advice only. */
export function PerformancePanel({ name }: { readonly name: string }) {
  const q = usePerformance(name);
  let body;
  if (q.isError) body = <ErrorState title={m.unavailable} onRetry={() => { void q.refetch(); }} />;
  else if (!q.data) body = <SkeletonRows label={m.title} />;
  else if (q.data.versions.length === 0) body = <p className="muted">{m.empty(q.data.windowDays)}</p>;
  else {
    const { versions, judge, minCalls, live } = q.data;
    const columns: readonly Column<Row>[] = [
      { id: 'measure', header: m.measure, cell: (r) => <>{m.names[r.id] ?? r.id}{r.kind === 'judged' && <span className="xs muted"> {m.advisory}</span>}</> },
      {
        id: 'target', header: m.target, align: 'end',
        cell: (r) => (r.target === null ? m.none : <>{show(r.id, r.target)}{r.blocks && <span className="xs muted"> {m.blocks}</span>}<span className="xs muted"> {m.from(r.minCalls)}</span></>),
      },
      ...versions.map((v): Column<Row> => ({
        id: v.version, align: 'end',
        header: `${formatVersion(v.version)}${v.version === live ? ` ${m.live}` : ''}, ${m.calls(v.calls)}`,
        cell: (r) => {
          const x = v.measures.find((y) => y.id === r.id);
          return <>{show(r.id, x?.value ?? null)}{x?.missed === true && <> <Pill tone="danger">{m.missed}</Pill></>}</>;
        },
      })),
    ];
    const base = versions.find((v) => v.version === live) ?? versions[0];
    body = (
      <div className="wf-card">
        <Table label={m.title} columns={columns} rows={base?.measures ?? []} getRowId={(r) => r.id} />
        <ul className="wf-checks" aria-label={m.costPerSuccess}>
          {versions.map((v) => (
            <li key={v.version}>
              <span>{m.costPerSuccess}, {formatVersion(v.version)}: {v.costPerSuccess === null ? m.none : `$${v.costPerSuccess.toFixed(4)}`}</span>
              {!v.enough && <span className="sm muted">{m.notEnough(minCalls)}</span>}
            </li>
          ))}
        </ul>
        <p className="sm muted">{m.judge(judge.agree, judge.n)}</p>
      </div>
    );
  }
  return <Panel title={m.title}>{body}<Propose name={name} live={q.data?.live ?? null} /></Panel>;
}

/** Ask the improvement loop for a candidate: the console collects the findings from the live version's calls. */
function Propose({ name, live }: { readonly name: string; readonly live: string | null }) {
  const can = useCan();
  const go = useMutation({ mutationFn: () => request(proposeEndpoint, { params: { name } }) });
  if (!can('studio.build') || live === null) return null;
  return (
    <div className="wf-card">
      <p className="sm muted">{m.proposeHint}</p>
      <Button size="sm" icon="sparkle" loading={go.isPending} onClick={() => { go.mutate(); }}>{m.propose}</Button>
      {go.isSuccess && <p className="sm" role="status">{m.proposed(go.data.findings)}</p>}
      <Problem error={go.error} />
    </div>
  );
}
