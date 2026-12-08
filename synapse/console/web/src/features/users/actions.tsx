import { useState, type ReactNode } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { isApiError, request } from '@/api';
import { useCan, useMe } from '@/auth';
import { Button, Menu, useToast, type MenuItem } from '@/ui';
import { AddDialog, ConfirmUserDialog, InviteDialog, RolesDialog, TeamDialog, TeamsDialog, rolesBelow, type InviteView } from './dialogs';
import { messages, problemFor } from './messages';
import { ROLE_ORDER, usersEndpoints, usersKey, type Invited, type UserItem } from './queries';

type Kind = 'add' | 'teams' | 'disable' | 'roles' | 'team';
interface Open { readonly kind: Kind; readonly user?: UserItem; readonly open: boolean; readonly n: number }

/** The roles this viewer may create (the server's authz.CREATES; it refuses anything else). */
const CREATES: Readonly<Record<string, readonly string[]>> = { superuser: ['admin'], admin: ['supervisor', 'flow_designer'], supervisor: ['agent'] };

export const topRole = (roles: readonly string[]): string => ROLE_ORDER[Math.max(...roles.map((r) => ROLE_ORDER.indexOf(r as (typeof ROLE_ORDER)[number])))] ?? 'agent';

/** One place for every user action: its dialogs, the one-time invite, and a per-row menu from the server's `can` list. */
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
  const onInvite = (result: Invited, again = false) => {
    setInvite({ name: result.user.name, staffId: result.user.staffId, code: result.invite.code, expiresAt: result.invite.expiresAt, copied: false, again, open: true });
  };
  const done = () => {
    if (invite && !invite.copied) push({ tone: 'warning', ...messages.invite.notCopied });
    setInvite((i) => i && { ...i, code: '', open: false });
  };

  const quick = useMutation({
    mutationFn: async ({ user }: { readonly user: UserItem; readonly kind: 'enable' }) => (await request(usersEndpoints.userEnable, { params: { id: user.id } })).user,
    gcTime: 0,
    onSuccess: async (user) => {
      push(messages.enabled(user.name));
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
    const items: MenuItem[] = [];
    const allowed = (action: UserItem['can'][number]) => user.can.includes(action);
    const live = user.status !== 'disabled';
    if (live && allowed('disable') && can('users.disable')) items.push({ label: a.disable, danger: true, onSelect: () => { open('disable', user); } });
    if (!live && allowed('enable') && can('users.disable')) items.push({ label: a.enable, onSelect: () => { quick.mutate({ user, kind: 'enable' }); } });
    if (live && user.can.length > 0 && can('users.create') && rolesBelow(user.role).length > 0) items.push({ label: a.roles, onSelect: () => { open('roles', user); } });
    if (user.can.length > 0 && can('teams.assign')) items.push({ label: a.team, onSelect: () => { open('team', user); } });
    if (items.length === 0) return null;
    // The menu is portaled but its events still bubble through React to the table row, which would open the person.
    return (
      <span onClick={(e) => { e.stopPropagation(); }} onKeyDown={(e) => { e.stopPropagation(); }}>
        <Menu text={a.manage} label={a.manageLabel(user.name)} items={items} />
      </span>
    );
  };

  const element = (
    <>
      {dialog?.kind === 'add' && creates !== undefined && <AddDialog key={dialog.n} open={dialog.open} roles={creates} onClose={close} onInvite={onInvite} />}
      {dialog?.kind === 'teams' && <TeamsDialog key={dialog.n} open={dialog.open} onClose={close} />}
      {dialog?.user && dialog.kind === 'disable' && <ConfirmUserDialog key={dialog.n} open={dialog.open} kind={dialog.kind} user={dialog.user} onClose={close} />}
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
