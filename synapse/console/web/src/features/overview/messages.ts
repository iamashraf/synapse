/** Every visible string of the overview. */
export const messages = {
  title: 'Overview',
  intro: 'What is set up and what needs a look. Each card opens its page.',
  health: { ok: 'Console API healthy', down: 'Console API not answering', loading: 'Checking the console API', okDev: 'Console API healthy, plain HTTP demo mode' },
  open: (page: string) => `Open ${page}`,
  figure: (n: number, unit: string, many: string) => `${String(n)} ${n === 1 ? unit : many}`,
  loading: (what: string) => `Loading ${what}`,
  errorTitle: (what: string) => `${what} is not available`,
  errorBody: 'The console API did not answer. Nothing was changed.',
  forbidden: (what: string) => `${what} needs a role you do not hold.`,
  flows: { title: 'Flows', empty: 'No flows yet', emptyBody: 'Draft a flow in the builder to start.', line: (live: number, drafts: number) => `${String(live)} published, ${String(drafts)} waiting as drafts` },
  lines: { title: 'Phone numbers', empty: 'No phone numbers yet', emptyBody: 'A number appears here once it is set up on the gateway.', line: (withNumber: number, test: number) => `${String(withNumber)} have a number, ${String(test)} take test calls only` },
  agents: { title: 'Specialist agents', empty: 'No specialist agents', emptyBody: 'The catalogue lists none.', line: (tools: number) => `${String(tools)} tools in the catalogue` },
  cost: { title: 'LLM cost, last 7 days', line: 'Tokens priced from the price table.', unpriced: 'unpriced', unpricedLine: 'A model has no price, so there is no total.' },
  quality: { title: 'Quality', line: 'Of the latest 50 finished calls, not yet reviewed.', none: 'All of the latest 50 calls reviewed' },
  audit: {
    title: 'Recent audit', table: 'Recent audit rows', empty: 'No audit rows', emptyBody: 'Nothing has been recorded yet.',
    unknownTime: 'Unknown',
    columns: { time: 'Time', actor: 'Actor', action: 'Action', outcome: 'Outcome' },
    chain: { ok: 'Chain intact', off: 'Chain off', broken: 'Chain broken', unreadable: 'Chain unreadable' },
  },
};
