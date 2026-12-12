export const liveMessages = {
  pausedTitle: 'Live updates paused.',
  stoppedTitle: 'Live updates stopped.',
  stoppedBody: 'The page may be out of date. If trying again does not help, reload the page.',
  busyTitle: 'Live updates are off in this tab.',
  busyBody: 'Too many console tabs are open for this sign-in. Close one, then try again.',
  retry: 'Try again',
  reconnecting: (attempt: number) => `Reconnecting (attempt ${String(attempt)}).`,
  showingFrom: (time: string) => ` Showing data from ${time}.`,
};
