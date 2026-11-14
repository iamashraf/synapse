/** Every string the sign-in screen shows. One message covers unknown user, wrong password and locked account. */
export const messages = {
  title: 'Sign in to Synapse console',
  skip: 'Skip to content',
  username: 'Username',
  usernameHint: 'Your staff id.',
  usernameRequired: 'Enter your username.',
  password: 'Password',
  passwordRequired: 'Enter your password.',
  submit: 'Sign in',
  invalid: {
    title: 'Could not sign in.',
    body: 'The username or password is not right, or the account is locked. Check both, then try again. If it keeps failing, ask an admin.',
  },
  server: { title: 'Cannot sign in right now.', body: 'Wait a moment, then try again.' },
  sessionLost: {
    title: 'Signed in, but this browser did not keep the session.',
    body: 'Open the console at exactly the address printed when the stack started (for example http://127.0.0.1:<port>), not at a different host name.',
  },
  tooMany: { title: 'Too many attempts.', body: 'Wait a minute, then try again.' },
  network: { title: 'Could not reach the server.', body: 'Check your connection, then try again.' },
  secondFactor: {
    title: 'Second step needed.',
    body: 'This account needs a second step that the console does not support yet. Ask an admin for help.',
  },
  ref: 'Error ref',
  sessionEnded: 'Your session has ended. Sign in to carry on.',
  devBanner: {
    title: 'Demo posture:',
    body: 'plain HTTP on this computer only (127.0.0.1). Do not enter a real password you use elsewhere.',
    openAt: 'Open at:',
    exact: 'Use this exact address; a different host name loses the session cookie.',
  },
} as const;
