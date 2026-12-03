import { isApiError, type Scenario } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { Button, DroppedNote, EmptyState, ErrorState, ForbiddenNotice, Link, PageHeader, Panel, PanelErrorBoundary, SkeletonRows, Table, useRouter, type Column } from '@/ui';
import { useUserActions, topRole } from './actions';
import { messages } from './messages';
import { useFixtureSession, useUsers, type UserItem } from './queries';
import { StatusCell, UserName, createdText, rolesText } from './shared';
import './UsersScreen.css';

/** `scenario` is for tests and the fixture demo only; the route renders it with none. */
export default function UsersScreen({ scenario }: { readonly scenario?: Scenario }) {
  const query = useUsers(scenario);
  const me = useMe();
  useFixtureSession();
  const actions = useUserActions();
  const { navigate } = useRouter();
  const viewer = topRole(me.roles);
  const forbidden = query.isError && isApiError(query.error) && query.error.forbidden;

  const columns: readonly Column<UserItem>[] = [
    { id: 'staffId', header: messages.columns.staffId, cell: (u) => <span className="mono">{u.staffId}</span>, sortValue: (u) => u.staffId },
    {
      id: 'name',
      header: messages.columns.username,
      cell: (u) => (
        <Link to={`/users/${u.staffId}`} aria-label={messages.open(u.name)}><UserName name={u.name} /></Link>
      ),
      sortValue: (u) => u.name,
    },
    { id: 'roles', header: messages.columns.roles, cell: (u) => <span className="tbl-prose">{rolesText(u.roles)}</span> },
    { id: 'team', header: messages.columns.team, cell: (u) => <span className="tbl-prose">{u.team?.name ?? messages.noTeam}</span> },
    { id: 'status', header: messages.columns.status, cell: (u) => <StatusCell user={u} /> },
    { id: 'created', header: messages.columns.created, cell: createdText },
    { id: 'actions', header: messages.columns.actions, cell: (u) => actions.rowActions(u) },
  ];

  let body;
  if (forbidden) body = <ForbiddenNotice what={messages.forbiddenWhat} needed={rolesFor('users.read')} yours={roleName(me.roles)} />;
  else if (query.isError) {
    const limited = isApiError(query.error) && query.error.status === 429;
    body = (
      <ErrorState title={messages.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(query.error) ? query.error.ref : undefined}>
        {limited ? messages.rateLimited.body : messages.error.body}
      </ErrorState>
    );
  } else if (!query.data) body = <SkeletonRows label={messages.loading} />;
  else if (query.data.items.length === 0) {
    const empty = messages.empty(viewer);
    body = <EmptyState title={empty.title} action={<Button size="sm" onClick={actions.openAdd}>{messages.add(actions.createsRole ?? ['agent'])}</Button>}>{empty.body}</EmptyState>;
  } else {
    body = (
      <Panel title={messages.panelTitle} body="flat">
        <Table
          label={messages.tableLabel}
          columns={columns}
          rows={query.data.items}
          getRowId={(u) => u.staffId}
          stickyFirstColumn
          onActivate={(u) => { navigate(`/users/${u.staffId}`); }}
        />
      </Panel>
    );
  }

  return (
    <div className="users col g4">
      <PageHeader title={messages.title} actions={forbidden ? undefined : actions.headerActions()}>{messages.intro}</PageHeader>
      <PanelErrorBoundary what="users">{body}</PanelErrorBoundary>
      <DroppedNote count={query.data?.dropped} />
      {actions.element}
    </div>
  );
}
