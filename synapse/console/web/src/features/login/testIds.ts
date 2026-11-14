/** Stable hooks for the demo's browser acceptance spec. Attributes only: nothing else depends on them. */
export const loginTestIds = {
  username: 'login-username',
  password: 'login-password',
  submit: 'login-submit',
  error: 'login-error',
  sessionLost: 'login-session-lost',
  devBanner: 'login-dev-banner',
} as const;
