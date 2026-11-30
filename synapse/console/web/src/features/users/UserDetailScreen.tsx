import { isApiError } from '@/api';
import { roleName, rolesFor, useMe } from '@/auth';
import { EmptyState, ErrorState, ForbiddenNotice, Link, PageHeader, Panel, PanelErrorBoundary, SkeletonRows, useParams } from '@/ui';
import { useUserActions } from './actions';
import { messages } from './messages';
import { useFixtureSession, useUsers } from './queries';
import { StatusCell, createdText, rolesText } from './shared';
import './UsersScreen.css';

/** /users/:uid. There is no single-user endpoint, so the person is found by staff ID in the list the viewer may see. */
export default function UserDetailScreen() {
  const { uid } = useParams('/users/:uid');
  const query = useUsers();
  const me = useMe();
  useFixtureSession();
  const actions = useUserActions();
  const user = query.data?.items.find((u) => u.staffId === uid);

  let body;
  if (query.isError) {
    body = isApiError(query.error) && query.error.forbidden
      ? <ForbiddenNotice what={messages.forbiddenWhat} needed={rolesFor('users.read')} yours={roleName(me.roles)} />
      : <ErrorState title={messages.error.title} onRetry={() => { void query.refetch(); }} reference={isApiError(query.error) ? query.error.ref : undefined}>{messages.error.body}</ErrorState>;
  } else if (!query.data) body = <SkeletonRows label={messages.loading} />;
  else if (!user) body = <EmptyState title={messages.detail.notFound.title}>{messages.detail.notFound.body}</EmptyState>;
  else {
    body = (
      <Panel title={messages.detail.panel}>
        <dl className="kv users-kv">
          <dt>{messages.columns.staffId}</dt><dd className="mono">{user.staffId}</dd>
          <dt>{messages.columns.roles}</dt><dd>{rolesText(user.roles)}</dd>
          <dt>{messages.columns.team}</dt><dd>{user.team?.name ?? messages.noTeam}</dd>
          <dt>{messages.columns.status}</dt><dd><StatusCell user={user} /></dd>
          <dt>{messages.columns.created}</dt><dd>{createdText(user)}</dd>
        </dl>
      </Panel>
    );
  }

  return (
    <div className="users col g4">
      <PageHeader title={user?.name ?? messages.title} actions={user ? actions.rowActions(user) : undefined}>
        {user ? messages.detail.summary(user.staffId, rolesText(user.roles)) : messages.intro}
      </PageHeader>
      <PanelErrorBoundary what="user">{body}</PanelErrorBoundary>
      <p className="sm"><Link to="/users">{messages.detail.back}</Link></p>
      {actions.element}
    </div>
  );
}
