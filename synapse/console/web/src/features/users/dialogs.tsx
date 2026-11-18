import { useState, type SyntheticEvent, type ReactNode } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { isApiError, request } from '@/api';
import { Banner, Button, ConfirmDialog, Dialog, DialogBody, DialogFooter, Field, Input, Select, formatDateTime, useToast } from '@/ui';
import { messages, problemFor, roleWord, type Action, type Problem } from './messages';
import { ROLE_ORDER, teamsKey, useTeams, usersEndpoints, usersKey, type Invited, type UserItem } from './queries';

/** The roles below `role`, highest first: the ones that can be held in addition to it. */
export const rolesBelow = (role: string): string[] => ROLE_ORDER.filter((r) => ROLE_ORDER.indexOf(r) < ROLE_ORDER.indexOf(role as (typeof ROLE_ORDER)[number])).reverse();

const toProblem = (action: Action, error: unknown): Problem =>
  problemFor(action, isApiError(error) ? error : { kind: 'network' });

function useRefresh() {
  const client = useQueryClient();
  return () => Promise.all([client.invalidateQueries({ queryKey: usersKey() }), client.invalidateQueries({ queryKey: teamsKey() })]);
}

/** A refusal from the server inside a dialog: the dialog stays open under it. */
export function ProblemBanner({ problem }: { readonly problem: Problem }) {
  return (
    <Banner tone="danger" title={problem.title}>
      <span>{problem.body}</span>
      {problem.ref !== undefined && <> {messages.reference} <span className="mono">{problem.ref}</span></>}
    </Banner>
  );
}

export type InviteHandler = (result: Invited, again?: boolean) => void;

interface Closing { readonly open: boolean; readonly onClose: () => void }

export function AddDialog({ open, onClose, role, onInvite }: Closing & { readonly role: string; readonly onInvite: InviteHandler }) {
  const refresh = useRefresh();
  const m = messages.add_;
  const [name, setName] = useState('');
  const [extra, setExtra] = useState<readonly string[]>([]);
  const [problem, setProblem] = useState<Problem | null>(null);
  const create = useMutation({
    // The invite goes to the caller's state and is not returned: mutation data stays in the cache.
    mutationFn: async () => {
      const result = await request(usersEndpoints.userCreate, { body: { name, roles: [role, ...extra] } });
      onInvite(result);
      return result.user;
    },
    gcTime: 0,
    onSuccess: async () => { onClose(); await refresh(); },
    onError: (error) => { setProblem(toProblem('create', error)); },
  });
  const submit = (event: SyntheticEvent) => {
    event.preventDefault();
    if (!create.isPending) create.mutate();
  };
  const onField = problem !== null && (problem.kind === 'nameTaken' || problem.kind === 'invalidName');
  return (
    <Dialog open={open} onClose={onClose} title={m.title(role)}>
      <form onSubmit={submit} noValidate>
        <DialogBody>
          <Field label={m.username} hint={m.usernameHint} {...(onField ? { error: problem.body } : {})}>
            {(control) => <Input {...control} autoComplete="off" spellCheck={false} value={name} onChange={(e) => { setName(e.target.value); setProblem(null); }} />}
          </Field>
          <p>{m.willBe(role)}</p>
          {rolesBelow(role).length > 0 && (
            <fieldset className="users-also">
              <legend>{m.also}</legend>
              {rolesBelow(role).map((r) => (
                <label key={r} className="chk">
                  <input type="checkbox" checked={extra.includes(r)} onChange={(e) => { setExtra(e.target.checked ? [...extra, r] : extra.filter((x) => x !== r)); }} /> {roleWord(r)}
                </label>
              ))}
            </fieldset>
          )}
          {problem !== null && !onField && <ProblemBanner problem={problem} />}
        </DialogBody>
        <DialogFooter>
          <Button onClick={onClose}>{m.cancel}</Button>
          <Button variant="primary" type="submit" loading={create.isPending}>{m.submit}</Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}

/** Disable, or reset a password. Both end in the user's list refreshing; a reset also yields an invite. */
export function ConfirmUserDialog({ open, onClose, user, kind, onInvite }: Closing & { readonly user: UserItem; readonly kind: 'disable' | 'reset' | 'invite'; readonly onInvite: InviteHandler }) {
  const refresh = useRefresh();
  const { push } = useToast();
  const [problem, setProblem] = useState<Problem | null>(null);
  const privileged = user.role === 'admin' || user.role === 'superuser';
  const run = useMutation({
    mutationFn: async () => {
      if (kind === 'disable') return (await request(usersEndpoints.userDisable, { params: { id: user.id } })).user;
      const result = await request(usersEndpoints.userReset, { params: { id: user.id } });
      onInvite(result, kind === 'invite');
      return result.user;
    },
    gcTime: 0,
    onSuccess: async () => {
      if (kind === 'disable') push(messages.disable.done(user.name));
      onClose();
      await refresh();
    },
    onError: (error) => {
      const found = toProblem(kind, error);
      setProblem(found);
      if (found.kind === 'notFound') void refresh();
    },
  });
  const d = messages.disable;
  const r = kind === 'invite' ? messages.reissue : messages.reset;
  return (
    <ConfirmDialog
      open={open}
      tone="danger"
      title={kind === 'disable' ? d.title(user.name) : r.title(user.name)}
      consequence={kind === 'disable' ? (privileged ? d.bodyAdmin : d.body)(user.name, user.staffId) : r.body}
      confirmLabel={kind === 'disable' ? d.confirm(user.name) : r.confirm(user.name)}
      {...(kind === 'disable' && privileged ? { requireText: user.name } : {})}
      busy={run.isPending}
      problem={problem && <ProblemBanner problem={problem} />}
      onConfirm={() => { run.mutate(); }}
      onCancel={onClose}
    />
  );
}

export function RolesDialog({ open, onClose, user }: Closing & { readonly user: UserItem }) {
  const refresh = useRefresh();
  const { push } = useToast();
  const m = messages.roles;
  const options = rolesBelow(user.role);
  const [held, setHeld] = useState<readonly string[]>(user.roles.filter((r) => r !== user.role));
  const [problem, setProblem] = useState<Problem | null>(null);
  const save = useMutation({
    mutationFn: () => request(usersEndpoints.userRoles, { params: { id: user.id }, body: { roles: [user.role, ...held] } }),
    gcTime: 0,
    onSuccess: async () => { push(m.done(user.name)); onClose(); await refresh(); },
    onError: (error) => { const found = toProblem('roles', error); setProblem(found); if (found.kind === 'notFound') void refresh(); },
  });
  return (
    <Dialog open={open} onClose={onClose} title={m.title(user.name)}>
      <DialogBody>
        <p>{m.body(user.role)}</p>
        <label className="chk"><input type="checkbox" checked disabled /> {m.main(user.role)}</label>
        {options.map((r) => (
          <label key={r} className="chk">
            <input type="checkbox" checked={held.includes(r)} onChange={(e) => { setHeld(e.target.checked ? [...held, r] : held.filter((x) => x !== r)); }} /> {roleWord(r)}
          </label>
        ))}
        {problem && <ProblemBanner problem={problem} />}
      </DialogBody>
      <DialogFooter>
        <Button onClick={onClose}>{messages.add_.cancel}</Button>
        <Button variant="primary" loading={save.isPending} onClick={() => { save.mutate(); }}>{m.submit(user.name)}</Button>
      </DialogFooter>
    </Dialog>
  );
}

export function TeamDialog({ open, onClose, user }: Closing & { readonly user: UserItem }) {
  const refresh = useRefresh();
  const { push } = useToast();
  const m = messages.team;
  const teams = useTeams(true);
  const [choice, setChoice] = useState<string | null>(user.team?.id ?? null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const move = useMutation({
    mutationFn: () => request(usersEndpoints.userTeam, { params: { id: user.id }, body: { teamId: choice } }),
    gcTime: 0,
    onSuccess: async (result) => { push(result.user.team ? m.done(user.name, result.user.team.name) : m.doneNone(user.name)); onClose(); await refresh(); },
    onError: (error) => { const found = toProblem('team', error); setProblem(found); if (found.kind === 'notFound') void refresh(); },
  });
  return (
    <Dialog open={open} onClose={onClose} title={m.title(user.name)}>
      <DialogBody>
        <Field label={m.label}>
          {(control) => (
            <Select {...control} value={choice ?? ''} onChange={(e) => { setChoice(e.target.value === '' ? null : e.target.value); }}>
              <option value="">{m.none}</option>
              {teams.data?.items.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </Select>
          )}
        </Field>
        {problem && <ProblemBanner problem={problem} />}
      </DialogBody>
      <DialogFooter>
        <Button onClick={onClose}>{messages.add_.cancel}</Button>
        <Button variant="primary" loading={move.isPending} onClick={() => { move.mutate(); }}>{m.submit(user.name)}</Button>
      </DialogFooter>
    </Dialog>
  );
}

export function TeamsDialog({ open, onClose }: Closing) {
  const refresh = useRefresh();
  const { push } = useToast();
  const m = messages.teamsDialog;
  const teams = useTeams(true);
  const [name, setName] = useState('');
  const [problem, setProblem] = useState<Problem | null>(null);
  const create = useMutation({
    mutationFn: () => request(usersEndpoints.teamCreate, { body: { name } }),
    gcTime: 0,
    onSuccess: async (result) => { push(m.done(result.team.name)); setName(''); await refresh(); },
    onError: (error) => { setProblem(toProblem('teamCreate', error)); },
  });
  const onField = problem !== null && (problem.kind === 'nameTaken' || problem.kind === 'invalidName');
  return (
    <Dialog open={open} onClose={onClose} title={m.title}>
      <form onSubmit={(e) => { e.preventDefault(); if (!create.isPending) create.mutate(); }} noValidate>
        <DialogBody>
          {teams.data?.items.length === 0 ? <p>{m.none}</p> : <ul>{teams.data?.items.map((t) => <li key={t.id}>{t.name}</li>)}</ul>}
          <Field label={m.nameLabel} hint={m.nameHint} {...(onField ? { error: problem.body } : {})}>
            {(control) => <Input {...control} autoComplete="off" value={name} onChange={(e) => { setName(e.target.value); setProblem(null); }} />}
          </Field>
          {problem !== null && !onField && <ProblemBanner problem={problem} />}
        </DialogBody>
        <DialogFooter>
          <Button onClick={onClose}>{m.close}</Button>
          <Button variant="primary" type="submit" loading={create.isPending}>{m.create}</Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}

export interface InviteView { readonly name: string; readonly staffId: string; readonly code: string; readonly expiresAt: string; readonly copied: boolean; readonly again: boolean }

/** The one-time code. Only Done closes it, so the code cannot be lost to a stray Escape. */
export function InviteDialog({ open, invite, onCopied, onDone }: { readonly open: boolean; readonly invite: InviteView | null; readonly onCopied: () => void; readonly onDone: () => void }): ReactNode {
  const m = messages.invite;
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(invite?.code ?? '');
      setCopyState('copied');
      onCopied();
    } catch {
      setCopyState('failed');
    }
  };
  return (
    <Dialog open={open} onClose={() => undefined} title={invite ? m.title(invite.name) : ''}>
      {invite && (
        <>
          <DialogBody>
            <div className="users-invite">
            <Button icon="copy" onClick={() => { void copy(); }}>{copyState === 'copied' ? m.copied : m.copy}</Button>
            <span role="status" className="sr">{copyState === 'copied' ? m.copied : ''}</span>
            {copyState === 'failed' && <Banner tone="warning" title={m.copyFailed} />}
            <dl className="kv users-kv">
              <dt>{m.username}</dt><dd className="mono">{invite.name}</dd>
              <dt>{m.staffId}</dt><dd className="mono">{invite.staffId}</dd>
              <dt>{m.validUntil}</dt><dd>{formatDateTime(invite.expiresAt)}</dd>
            </dl>
            <div className="field">
              <span className="lbl">{m.code}</span>
              <output className="users-code mono" aria-label={m.code}>{invite.code}</output>
            </div>
            <Banner tone="unverified" title={m.note} />
            {invite.again && <p>{m.earlierStops}</p>}
            <p className="hint">{m.keep}</p>
            </div>
          </DialogBody>
          <DialogFooter>
            <Button variant="primary" onClick={onDone}>{m.done}</Button>
          </DialogFooter>
        </>
      )}
    </Dialog>
  );
}
