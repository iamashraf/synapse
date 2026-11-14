import { useState, type ReactNode } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { isApiError, request } from '@/api';
import { useCan, useMe } from '@/auth';
import { Button, useToast } from '@/ui';
import { AddDialog, ConfirmUserDialog, InviteDialog, RolesDialog, TeamDialog, TeamsDialog, rolesBelow, type InviteView } from './dialogs';
import { messages, problemFor } from './messages';
import { ROLE_ORDER, usersEndpoints, usersKey, type Invited, type UserItem } from './queries';

type Kind = 'add' | 'teams' | 'disable' | 'reset' | 'roles' | 'team';
interface Open { readonly kind: Kind; readonly user?: UserItem; readonly open: boolean; readonly n: number }

/** The role this viewer creates: one level down. */
const CREATES: Readonly<Record<string, string>> = { superuser: 'admin', admin: 'supervisor', supervisor: 'agent' };

export const topRole = (roles: readonly string[]): string => ROLE_ORDER[Math.max(...roles.map((r) => ROLE_ORDER.indexOf(r as (typeof ROLE_ORDER)[number])))] ?? 'agent';

/** One place for every user action: its dialogs, the one-time invite, and per-row buttons from the server's `can` list. */
export function useUserActions() {
  const me = useMe();
  const can = useCan();
  const client = useQueryClient();
  const { push } = useToast();
  const [dialog, setDialog] = useState<Open | null>(null);
  // The invite code lives only here: never in the query cache, storage or URL. It is cleared on close and when the screen unmounts.
  const [invite, setInvite] = useState<(InviteView & { readonly open: boolean }) | null>(null);
  const viewerTop = topRole(me.roles);
  const creates = CREATES[viewerTop];

  const open = (kind: Kind, user?: UserItem) => { setDialog((d) => ({ kind, ...(user ? { user } : {}), open: true, n: (d?.n ?? 0) + 1 })); };
  const close = () => { setDialog((d) => d && { ...d, open: false }); };
  const onInvite = (result: Invited) => {
    setInvite({ name: result.user.name, staffId: result.user.staffId, code: result.invite.code, expiresAt: result.invite.expiresAt, copied: false, open: true });
  };
  const done = () => {
    if (invite && !invite.copied) push({ tone: 'warning', ...messages.invite.notCopied });
    setInvite((i) => i && { ...i, code: '', open: false });
  };

  const quick = useMutation({
    mutationFn: async ({ user, kind }: { readonly user: UserItem; readonly kind: 'enable' | 'invite' }) => {
      if (kind === 'enable') return (await request(usersEndpoints.userEnable, { params: { id: user.id } })).user;
      const result = await request(usersEndpoints.userReset, { params: { id: user.id } });
      onInvite(result);
      return result.user;
    },
    gcTime: 0,
    onSuccess: async (user, { kind }) => {
      if (kind === 'enable') push(messages.enabled(user.name));
      await client.invalidateQueries({ queryKey: usersKey() });
    },
    onError: (error, { kind }) => {
      const problem = problemFor(kind, isApiError(error) ? error : { kind: 'network' });
      push({ tone: 'danger', title: problem.title, body: `${problem.body}${problem.ref === undefined ? '' : ` ${messages.reference} ${problem.ref}`}` });
      if (problem.kind === 'notFound') void client.invalidateQueries({ queryKey: usersKey() });
    },
  });

  const a = messages.action;
  const rowActions = (user: UserItem): ReactNode => {
    const buttons: ReactNode[] = [];
    const allowed = (action: UserItem['can'][number]) => user.can.includes(action);
    const live = user.status !== 'disabled';
    if (live && allowed('reset_password') && can('users.reset')) {
      buttons.push(user.status === 'invited'
        ? <Button key="invite" size="sm" aria-label={a.inviteLabel(user.name)} onClick={() => { quick.mutate({ user, kind: 'invite' }); }}>{a.invite}</Button>
        : <Button key="reset" size="sm" variant="danger" aria-label={a.resetLabel(user.name)} onClick={() => { open('reset', user); }}>{a.reset}</Button>);
    }
    if (live && allowed('disable') && can('users.disable')) buttons.push(<Button key="disable" size="sm" variant="danger" aria-label={a.disableLabel(user.name)} onClick={() => { open('disable', user); }}>{a.disable}</Button>);
    if (!live && allowed('enable') && can('users.disable')) buttons.push(<Button key="enable" size="sm" aria-label={a.enableLabel(user.name)} onClick={() => { quick.mutate({ user, kind: 'enable' }); }}>{a.enable}</Button>);
    if (live && user.can.length > 0 && can('users.create') && rolesBelow(user.role).length > 0) buttons.push(<Button key="roles" size="sm" aria-label={a.rolesLabel(user.name)} onClick={() => { open('roles', user); }}>{a.roles}</Button>);
    if (user.can.length > 0 && can('teams.manage')) buttons.push(<Button key="team" size="sm" aria-label={a.teamLabel(user.name)} onClick={() => { open('team', user); }}>{a.team}</Button>);
    return buttons.length === 0 ? null : <span className="users-actions">{buttons}</span>;
  };

  const element = (
    <>
      {dialog?.kind === 'add' && creates !== undefined && <AddDialog key={dialog.n} open={dialog.open} role={creates} onClose={close} onInvite={onInvite} />}
      {dialog?.kind === 'teams' && <TeamsDialog key={dialog.n} open={dialog.open} onClose={close} />}
      {dialog?.user && (dialog.kind === 'disable' || dialog.kind === 'reset') && <ConfirmUserDialog key={dialog.n} open={dialog.open} kind={dialog.kind} user={dialog.user} onClose={close} onInvite={onInvite} />}
      {dialog?.user && dialog.kind === 'roles' && <RolesDialog key={dialog.n} open={dialog.open} user={dialog.user} onClose={close} />}
      {dialog?.user && dialog.kind === 'team' && <TeamDialog key={dialog.n} open={dialog.open} user={dialog.user} onClose={close} />}
      <InviteDialog open={invite?.open ?? false} invite={invite} onCopied={() => { setInvite((i) => i && { ...i, copied: true }); }} onDone={done} />
    </>
  );

  return {
    element,
    rowActions,
    /** The header buttons: Teams (admin) and Add <role>. */
    headerActions: (): ReactNode => (
      <>
        {can('teams.manage') && <Button onClick={() => { open('teams'); }}>{messages.teams}</Button>}
        {can('users.create') && creates !== undefined && <Button variant="primary" icon="plus" onClick={() => { open('add'); }}>{messages.add(creates)}</Button>}
      </>
    ),
    openAdd: () => { open('add'); },
    viewerTop,
    createsRole: creates,
  };
}
