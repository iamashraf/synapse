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
  tooMany: { title: 'Too many attempts.', body: 'Wait a minute, then try again.' },
  network: { title: 'Could not reach the server.', body: 'Check your connection, then try again.' },
  secondFactor: {
    title: 'Second step needed.',
    body: 'This account needs a second step that the console does not support yet. Ask an admin for help.',
  },
  ref: 'Error ref',
} as const;
