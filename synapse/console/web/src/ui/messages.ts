/** Strings that belong to ui/ itself. */
const capital = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1);

export const messages = {
  audited: 'Audited',
  stale: 'Showing the last data received. It may be out of date.',
  /** "{What} needs {needed}. You are signed in as {yours}. Ask an administrator if you need access." The last sentence is
      left out for the roles that manage accounts themselves (roleName of admin and superuser): they have no one to ask. */
  forbidden: (what: string, needed: string, yours: string) =>
    `${capital(what)} needs ${needed}. You are signed in as ${yours}.${yours === 'an administrator' || yours === 'a superuser' ? '' : ' Ask an administrator if you need access.'}`,
};
