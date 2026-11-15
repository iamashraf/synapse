import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, isApiError, request } from '@/api';
import { Banner, Button, ConfirmDialog, Panel, Skeleton, formatDateTime } from '@/ui';
import { modes, routingGet, routingPut, type RoutingMode } from './routing';
import { routing as m } from './routingMessages';

interface Problem {
  readonly title: string;
  readonly body: string;
}

const problemFor = (error: unknown): Problem => {
  if (!isApiError(error)) return m.problems.other;
  if (error.status === 422) return m.problems.refused;
  if (error.status === 403) return m.problems.forbidden;
  if (error.status === 401) return m.problems.signedOut;
  if (error.kind === 'network' || error.kind === 'timeout') return m.problems.network;
  return m.problems.other;
};

/** Admin and supervisor only (the caller checks the permission). Shows the mode, changes it after a confirm. */
export function RoutingPanel() {
  const client = useQueryClient();
  const query = useQuery(apiQuery(routingGet));
  const current = query.data?.mode;
  const [chosen, setChosen] = useState<RoutingMode | undefined>();
  const [open, setOpen] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [problem, setProblem] = useState<Problem | undefined>();
  const [announce, setAnnounce] = useState('');
  const shown = chosen ?? current;
  // Someone else changed it while the dialog was open: current now equals the pick, so there is nothing left to do.
  const stale = open && current !== undefined && current === chosen;

  const save = useMutation({
    // `mode` is a number the radio set; the server refuses anything but an integer 0 to 2. `version` is the one on screen: a stale one is a 409.
    mutationFn: (mode: RoutingMode) => request(routingPut, { body: { mode, version: query.data?.version ?? 0 } }),
    onSuccess: async (saved) => {
      client.setQueryData(apiQuery(routingGet).queryKey, saved);
      setAnnounce(m.saved(m.modes[saved.mode].name));
      setChosen(undefined);
      setOpen(false);
      await client.invalidateQueries({ queryKey: apiQuery(routingGet).queryKey });
    },
    onError: async (error) => {
      if (isApiError(error) && error.status === 409) {
        // Someone saved first: drop the pick, show what is there now and say so.
        setConflict(true);
        setAnnounce(`${m.conflict.title} ${m.conflict.body}`);
        setChosen(undefined);
        setOpen(false);
        await client.invalidateQueries({ queryKey: apiQuery(routingGet).queryKey });
        return;
      }
      const found = problemFor(error);
      setProblem(found);
      setAnnounce(`${found.title} ${found.body}`);
    },
  });

  let body;
  if (query.isPending) body = <Skeleton />;
  else if (current === undefined) {
    const forbidden = isApiError(query.error) && query.error.status === 403;
    const text = forbidden ? m.forbidden : m.loadFailed;
    body = (
      <Banner tone={forbidden ? 'warning' : 'danger'} title={text.title} {...(forbidden ? {} : { action: <Button onClick={() => { void query.refetch(); }}>{m.retry}</Button> })}>
        {text.body}
      </Banner>
    );
  } else {
    body = (
      <div className="set-form">
        {conflict && <Banner tone="warning" title={m.conflict.title}>{m.conflict.body}</Banner>}
        {query.isError && <Banner tone="warning" title={m.stale.title}>{m.stale.body}</Banner>}
        <fieldset className="set-modes">
          <legend>{m.legend}</legend>
          {modes.map((mode) => (
            <label key={mode} className="set-mode">
              <input type="radio" name="routing-mode" value={mode} checked={shown === mode} onChange={() => { setChosen(mode); }} />
              <span>
                <b>{m.modes[mode].name}</b>{mode === current && <> ({m.current})</>}
                <span className="hint">{m.modes[mode].text}</span>
              </span>
            </label>
          ))}
        </fieldset>
        <p className="sm muted">{query.data?.changed_by != null && query.data.changed_at != null ? m.lastChange(query.data.changed_by, formatDateTime(query.data.changed_at * 1000)) : m.neverChanged}</p>
        <div className="set-foot">
          <Button variant="primary" onClick={() => { setProblem(undefined); setConflict(false); setOpen(true); }} {...(chosen === undefined || chosen === current ? { disabledReason: m.same } : {})}>{m.change}</Button>
        </div>
      </div>
    );
  }

  return (
    <Panel title={m.title} headingLevel={2}>
      <p className="sm muted set-lead-p">{m.lead}</p>
      {body}
      <div className="sr" role="status" aria-live="polite" aria-atomic="true">{announce}</div>
      {current !== undefined && chosen !== undefined && (
        <ConfirmDialog
          open={open}
          title={m.confirmTitle}
          consequence={stale ? m.alreadySet(m.modes[chosen].name) : m.consequence(m.modes[current].name, m.modes[chosen].name)}
          confirmLabel={m.confirm(m.modes[chosen].name)}
          busy={save.isPending}
          problem={problem && <Banner tone="danger" title={problem.title}>{problem.body}</Banner>}
          {...(stale ? { disabledReason: m.alreadySet(m.modes[chosen].name) } : {})}
          onConfirm={() => { save.mutate(chosen); }}
          onCancel={() => { setOpen(false); }}
        />
      )}
    </Panel>
  );
}
