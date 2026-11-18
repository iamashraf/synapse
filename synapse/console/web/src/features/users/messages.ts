/** Every visible string of the Users screen. */
export type Action = 'create' | 'disable' | 'enable' | 'reset' | 'invite' | 'roles' | 'team' | 'teamCreate';

const notDone: Readonly<Record<Action, string>> = {
  create: 'Not created.',
  disable: 'Not disabled.',
  enable: 'Not enabled.',
  reset: 'Password not reset.',
  invite: 'No new invite.',
  roles: 'Roles not changed.',
  team: 'Team not changed.',
  teamCreate: 'Team not created.',
};

export const roleWord = (role: string): string => ({ agent: 'Agent', supervisor: 'Supervisor', admin: 'Admin', superuser: 'Superuser' })[role] ?? role;
const lower = (role: string) => roleWord(role).toLowerCase();

export const messages = {
  title: 'Users',
  intro: 'Who you manage, and whether they can sign in.',
  tableLabel: 'Users list',
  panelTitle: 'People',
  columns: { staffId: 'Staff ID', username: 'Username', roles: 'Roles', team: 'Team', status: 'Status', created: 'Created', actions: 'Actions' },
  noTeam: 'No team',
  loading: 'Loading users',
  empty: (role: string) => ({
    title: role === 'supervisor' ? 'No agents in your team yet' : 'No people to manage yet',
    body: 'Add a person. They get an invite code to set their own password.',
  }),
  error: { title: 'Could not load users.', body: 'The console API did not answer. Nothing was changed.' },
  rateLimited: { title: 'Could not load users.', body: 'Too many attempts. Wait a minute, then try again.' },
  forbiddenWhat: 'the users page',
  footer: (role: string) => (role === 'admin' ? 'You manage supervisors and agents. Rows without buttons are people you do not manage.' : role === 'supervisor' ? 'You see and manage the agents of your team.' : 'You manage admins. Admins manage everyone below them.'),
  status: { active: 'Active', invited: 'Invited', expired: 'Invite expired', disabled: 'Disabled' },
  expiresIn: (words: string) => `expires in ${words}`,
  add: (role: string) => `Add ${lower(role)}`,
  teams: 'Teams',
  open: (name: string) => `Open ${name}`,
  action: {
    disable: 'Disable...',
    enable: 'Enable',
    reset: 'Reset password...',
    invite: 'Send a new invite',
    roles: 'Change roles...',
    team: 'Assign team...',
    disableLabel: (name: string) => `Disable ${name}`,
    enableLabel: (name: string) => `Enable ${name}`,
    resetLabel: (name: string) => `Reset password for ${name}`,
    inviteLabel: (name: string) => `Send a new invite to ${name}`,
    rolesLabel: (name: string) => `Change roles of ${name}`,
    teamLabel: (name: string) => `Assign a team to ${name}`,
  },
  add_: {
    title: (role: string) => `Add a ${lower(role)}`,
    username: 'Username',
    usernameHint: '3 to 32 characters: lower case letters, numbers, dot, underscore, hyphen.',
    willBe: (role: string) => `They will be a ${lower(role)}.`,
    also: 'Also give them',
    submit: 'Create user',
    cancel: 'Cancel',
  },
  invite: {
    title: (name: string) => `Invite for ${name}`,
    username: 'Username',
    staffId: 'Staff ID',
    validUntil: 'Valid until',
    code: 'Invite code',
    copy: 'Copy code',
    copied: 'Copied',
    copyFailed: 'Could not copy. Select the code and copy it by hand.',
    note: 'This code is shown once. Give it to them with their username. It works one time.',
    earlierStops: 'Any earlier invite code for this user has stopped working.',
    keep: 'Copying leaves the code on your clipboard until you copy something else. The code stays on screen if you switch tabs. Press Done when you have passed it on.',
    done: 'Done',
    notCopied: { title: 'The invite code was not copied.', body: 'Send a new invite from the list to get another.' },
  },
  disable: {
    title: (name: string) => `Disable ${name}?`,
    body: (name: string, staffId: string) => `${name} (${staffId}) cannot sign in until you enable them again. Their history stays.`,
    bodyAdmin: (name: string, staffId: string) => `${name} (${staffId}) cannot sign in until a superuser enables them again.`,
    confirm: (name: string) => `Disable ${name}`,
    done: (name: string) => ({ tone: 'success' as const, title: `${name} is disabled.` }),
  },
  reissue: {
    title: (name: string) => `Send a new invite to ${name}?`,
    body: 'Any earlier invite code stops working. You get a new code to give them. It is shown once.',
    confirm: (name: string) => `Send a new invite to ${name}`,
  },
  reset: {
    title: (name: string) => `Reset the password for ${name}?`,
    body: 'Their current password stops working. You get an invite code to give them. It is shown once.',
    confirm: (name: string) => `Reset password for ${name}`,
  },
  enabled: (name: string) => ({ tone: 'success' as const, title: `${name} can sign in again.` }),
  roles: {
    title: (name: string) => `Roles for ${name}`,
    body: (role: string) => `Their main role stays ${lower(role)}. Choose the other roles they also hold.`,
    main: (role: string) => `${roleWord(role)} (main role)`,
    submit: (name: string) => `Save roles for ${name}`,
    done: (name: string) => ({ tone: 'success' as const, title: `Roles saved for ${name}.` }),
  },
  team: {
    title: (name: string) => `Team for ${name}`,
    label: 'Team',
    none: 'No team',
    submit: (name: string) => `Move ${name}`,
    done: (name: string, team: string) => ({ tone: 'success' as const, title: `${name} is in ${team}.` }),
    doneNone: (name: string) => ({ tone: 'success' as const, title: `${name} has no team.` }),
  },
  teamsDialog: {
    title: 'Teams',
    none: 'There are no teams yet.',
    nameLabel: 'New team name',
    nameHint: '1 to 64 characters: letters, numbers, space, dot, hyphen, underscore.',
    create: 'Create team',
    close: 'Close',
    done: (name: string) => ({ tone: 'success' as const, title: `Team ${name} created.` }),
  },
  detail: {
    back: 'Back to Users',
    panel: 'Details',
    notFound: { title: 'This person was not found', body: 'They may not exist, or they are not yours to manage.' },
    summary: (staffId: string, roles: string) => `${staffId} - ${roles}`,
  },
  reference: 'Error ref',
  problem: {
    nameTaken: 'That username is already used. Choose another.',
    invalidName: 'Use 3 to 32 characters: lower case letters, numbers, dot, underscore or hyphen.',
    invalidTeamName: 'Use 1 to 64 characters: letters, numbers, space, dot, hyphen or underscore.',
    cannot: 'You cannot do that for this person. Reload the page and try again.',
    lastSuperuser: 'This is the only active superuser. Make another one first.',
    cannotDisableSelf: 'You cannot disable your own account.',
    demoPosture: 'A demo account can only be enabled in the demo setup.',
    notFound: 'This person no longer exists or is not yours to manage. The list is refreshed.',
    rateLimited: 'Too many attempts. Wait a minute, then try again.',
    network: 'Could not reach the server. Nothing was changed. Try again.',
    other: 'Something went wrong. Nothing was changed. Try again.',
  },
} as const;

export interface Problem {
  readonly kind: 'nameTaken' | 'invalidName' | 'notFound' | 'other';
  readonly title: string;
  readonly body: string;
  readonly ref?: string | undefined;
}

/** Maps a failed call to plain words. Server text is never shown. */
export function problemFor(action: Action, error: { readonly kind?: string; readonly status?: number | undefined; readonly code?: string | undefined; readonly ref?: string | undefined }): Problem {
  const p = messages.problem;
  const make = (kind: Problem['kind'], body: string): Problem => ({ kind, title: notDone[action], body, ref: error.ref });
  if (error.status === 429 || error.code === 'rate_limited') return make('other', p.rateLimited);
  if (error.code === 'name_taken') return make('nameTaken', p.nameTaken);
  if (error.code === 'invalid_name') return make('invalidName', action === 'teamCreate' ? p.invalidTeamName : p.invalidName);
  if (error.code === 'last_superuser') return make('other', p.lastSuperuser);
  if (error.code === 'cannot_disable_self') return make('other', p.cannotDisableSelf);
  if (error.code === 'demo_posture') return make('other', p.demoPosture);
  if (error.status === 404 || error.code === 'not_found') return make('notFound', p.notFound);
  if (error.status === 403 || error.code === 'forbidden' || error.code === 'invalid_role') return make('other', p.cannot);
  if (error.kind === 'network' || error.kind === 'timeout') return make('other', p.network);
  return make('other', p.other);
}
