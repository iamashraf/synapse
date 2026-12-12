import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, request, type FlowSummary, type Line } from '@/api';
import { Banner, ConfirmDialog, Field, IdText, Input, Select, formatVersion, flowStateLabel, refusalLabel, SkeletonRows, useToast } from '@/ui';
import { bindProblem, type BindProblem } from './bindProblem';
import { messages } from './messages';

const m = messages.dialog;
const numeric = (a: string, b: string) => a.localeCompare(b, 'en', { numeric: true });
// Local on purpose: a feature may not import another feature (architecture.test.ts).
const newestFirst = <V extends { readonly version: string }>(versions: readonly V[]): V[] => [...versions].sort((a, b) => numeric(b.version, a.version));
const E164 = /^\+[1-9][0-9]{6,14}$/;
const target = (flow: string, version: string) => messages.runs(flow, formatVersion(version));

interface Props {
  readonly open: boolean;
  readonly line: Line;
  /** Undefined until the versions load: the dialog says so and cannot confirm. */
  readonly flows: readonly FlowSummary[] | undefined;
  readonly failed: boolean;
  readonly onClose: () => void;
}

/** Pick a flow and version for one phone number, read exactly what changes, then confirm. A rollback is a bind to an earlier version. */
export function BindDialog({ open, line, flows: loaded, failed, onClose }: Props) {
  const flows = loaded ?? [];
  const client = useQueryClient();
  const { push } = useToast();
  const [flow, setFlow] = useState(line.flow);
  const [version, setVersion] = useState(line.version);
  const [number, setNumber] = useState(line.number ?? '');
  const [problem, setProblem] = useState<BindProblem | null>(null);
  const versions = newestFirst(flows.find((f) => f.name === flow)?.versions ?? []);
  // The phone number may run a flow or version the list no longer has (retired, or a stale list): keep it choosable, labelled.
  const known = versions.some((v) => v.version === line.version);
  const typed = number.trim();
  const numberChanged = typed !== (line.number ?? '');
  const numberBad = numberChanged && typed !== '' && !E164.test(typed);
  const unchanged = flow === line.flow && version === line.version && !numberChanged;
  const numberOnly = numberChanged && flow === line.flow && version === line.version;
  const rollback = flow === line.flow && numeric(version, line.version) < 0;
  const refresh = () => Promise.all([
    client.invalidateQueries({ queryKey: apiQuery(endpoints.lines).queryKey }),
    client.invalidateQueries({ queryKey: apiQuery(endpoints.flows).queryKey }),
  ]);
  const bind = useMutation({
    // `expected` is what this dialog showed: the server refuses if the phone number moved meanwhile.
    mutationFn: () => request(endpoints.bindLine, { params: { id: line.id }, body: { flow, version, expected: { flow: line.flow, version: line.version }, ...(numberChanged ? { number: typed === '' ? null : typed } : {}) } }),
    onSuccess: async () => {
      await refresh();
      push({ tone: 'success', ...messages.done(line.label, target(flow, version)) });
      onClose();
    },
    onError: (error) => {
      const found = bindProblem(error);
      setProblem(found);
      if (found.kind === 'stale' || found.kind === 'notFound') void refresh();
    },
  });
  const pickFlow = (next: string) => {
    setFlow(next);
    const newest = newestFirst(flows.find((f) => f.name === next)?.versions ?? [])[0];
    setVersion(next === line.flow ? line.version : newest?.version ?? '');
    setProblem(null);
  };
  return (
    <ConfirmDialog
      open={open}
      title={rollback ? m.rollbackTitle(line.label) : m.changeTitle(line.label)}
      consequence={
        <>
          {m.now(line.label, line.flow, formatVersion(line.version))}{' '}
          {!unchanged && <>{m.change(line.label, target(line.flow, line.version), target(flow, version))} {rollback ? m.rollback : flow !== line.flow ? m.other : ''}</>}
        </>
      }
      confirmLabel={numberOnly ? m.confirmNumber : rollback ? m.confirmRollback(target(flow, version)) : m.confirmChange(target(flow, version))}
      busy={bind.isPending}
      problem={
        problem && (
          <Banner tone="danger" title={problem.title}>
            {problem.body}
            {problem.reasons !== undefined && (
              <ul>
                {problem.reasons.length === 0 ? <li>{m.noReason}</li> : problem.reasons.map((r, i) => <li key={`${String(i)}-${r}`}>{refusalLabel(r)}</li>)}
              </ul>
            )}
            {problem.ref !== undefined && <> {m.reference} <IdText value={problem.ref} label="reference" copy /></>}
          </Banner>
        )
      }
      {...(loaded === undefined ? { disabledReason: failed ? messages.versionsUnavailable : messages.loadingVersions } : numberBad ? { disabledReason: m.numberBad } : version === '' ? { disabledReason: m.noVersion } : unchanged ? { disabledReason: m.sameChoice } : {})}
      onConfirm={() => { bind.mutate(); }}
      onCancel={onClose}
    >
      {loaded === undefined ? !failed && <SkeletonRows label={messages.loadingVersions} /> : (
        <>
          <Field label={m.flow}>
            {(control) => (
              <Select
                {...control}
                value={flow}
                options={[...flows.map((f) => ({ value: f.name, label: f.name })), ...(flows.some((f) => f.name === line.flow) ? [] : [{ value: line.flow, label: `${line.flow} (${m.notListed})` }])]}
                onValueChange={pickFlow}
              />
            )}
          </Field>
          <Field label={m.version}>
            {(control) => (
              <Select
                {...control}
                value={version}
                options={[
                  ...versions.map((v) => ({ value: v.version, label: m.versionOption(formatVersion(v.version), flowStateLabel(v.state), flow === line.flow && v.version === line.version) })),
                  ...(flow === line.flow && !known ? [{ value: line.version, label: m.versionOption(formatVersion(line.version), m.notListed, true) }] : []),
                ]}
                onValueChange={(v) => { setVersion(v); setProblem(null); }}
              />
            )}
          </Field>
        </>
      )}
      <Field label={m.number} {...(numberBad ? { error: m.numberBad } : { hint: m.numberHint })}>
        {(control) => <Input {...control} value={number} onChange={(event) => { setNumber(event.target.value); setProblem(null); }} />}
      </Field>
    </ConfirmDialog>
  );
}
