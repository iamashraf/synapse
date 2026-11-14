/** The caller page is served by call-state, not this app (contract v1.2). */
export const callerBase = 'https://call.localhost:8800/';

/** The caller page link for one line. Test traffic only. */
export const callerUrl = (lineId: string) => `${callerBase}?line=${encodeURIComponent(lineId)}&test=1`;

/** Every string the simulator page shows. Line data goes through UntrustedText. */
export const messages = {
  title: 'Caller simulator',
  banner: 'Caller simulator: test traffic only. Not a customer product.',
  explainer: 'Pick a line below and open the caller page. It starts a test call on that line. Then watch the call on the',
  wall: 'Live wall',
  tableLabel: 'Lines you can call',
  loading: 'Loading lines',
  columns: { line: 'Line', number: 'Number', flow: 'Flow', action: 'Caller page' },
  testOnly: 'Test only',
  noNumber: 'No number',
  open: 'Open caller page',
  empty: { title: 'No lines yet', body: 'Lines appear here once they are set up.' },
  error: { title: 'Could not load the lines.', body: 'The console API did not answer. Your data is unchanged.' },
  forbidden: 'Lines need the supervisor role. Ask a supervisor if you need access.',
} as const;
