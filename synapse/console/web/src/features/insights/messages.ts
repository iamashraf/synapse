import type { Tone } from '@/ui';

const n = (count: number, one: string, many: string) => `${String(count)} ${count === 1 ? one : many}`;
const word = (map: Readonly<Record<string, string>>, key: string) => map[key] ?? key;

/** Every visible string of the insights panels. Closed lists from the server show as words; an unknown one shows as sent. */
export const messages = {
  tab: 'How it is doing',
  /** The knowledge service's closed topic list (synapse/console/documents_api.py TAGS), as words. */
  topic: (tag: string) => word({ accounts: 'Accounts', cards: 'Cards', fees: 'Fees', international: 'International', lending: 'Lending', mortgages: 'Mortgages', offers: 'Offers', payments: 'Payments', savings: 'Savings', service: 'Service' }, tag),
  loading: 'Loading how this agent is doing',
  forbidden: 'How this agent is doing needs the prompts permission, which your role does not hold.',
  errorTitle: 'Could not load how this agent is doing.',
  errorBody: 'The console did not answer. Nothing was changed.',
  noAgent: 'Choose an agent in Parameters to see how it is doing.',
  unknownAgent: (agent: string) => `${agent} has no prompt record, so there are no counts to show.`,
  calls: {
    title: 'Recent calls',
    note: 'Counted per call from the newest part of the audit log, not a date range. A call that uses two agents counts for both.',
    off: 'Call counts are off: call-state is not configured on this server.',
    unavailable: 'Call counts are unavailable: call-state is not reachable right now.',
    noRunning: 'No version of this agent is running in calls yet.',
    noCalls: 'No calls are counted for the running version.',
    running: (v: string) => `Running version ${v}`,
    rows: { calls: 'Calls', refused: 'Refusals', handoffs: 'Hand-offs', guardFlags: 'Guard flags', toPerson: 'Passed to a person' },
  },
  scorecard: { title: 'Quality scorecard', none: 'No scored calls yet.', line: (calls: number) => `From ${n(calls, 'scored call', 'scored calls')}`, yes: 'Yes', partly: 'Partly', no: 'No' },
  prompt: {
    title: 'Prompt',
    feedback: (total: number, improve: number) => `${n(total, 'feedback note', 'feedback notes')} on the running version, ${String(improve)} flagged to improve`,
    candidates: (c: number) => `${n(c, 'new version waits', 'new versions wait')} for review`,
    nothing: 'No feedback and nothing waiting.',
    open: 'Review and release',
  },
  change: { title: 'Change this agent', body: 'Tools, guardrail, policies, knowledge tags and tier rules are set on the agents page.', open: 'Open agents' },
  misses: {
    title: 'Knowledge misses',
    note: (days: number) => `Last ${String(days)} days. Counts, reasons and topics only.`,
    none: (days: number) => `No misses in the last ${String(days)} days.`,
    total: (c: number) => n(c, 'miss', 'misses'),
    reasons: 'Reasons',
    topics: 'Topics',
    noTopic: 'No topic recorded',
    questions: 'Newest questions',
    asked: (c: number) => `asked ${String(c)} times`,
    openAnswer: 'Open answer',
    addDocument: 'Add or edit a document',
    addDocumentTopic: (tag: string) => `Add a document for ${tag}`,
    errorTitle: 'Could not load knowledge misses.',
    forbidden: 'Knowledge misses need a role you do not hold.',
    reason: (k: string) => word({ not_in_corpus: 'Not in the documents', failed_check: 'Failed a check', partial: 'Partly answered', low_grounding: 'Weak match to the documents', reviewed_incorrect: 'Reviewed as incorrect' }, k),
    sub: (k: string) => word({ uncited: 'no citation', figures: 'figures', advice: 'advice', currency: 'out of date', other: 'other' }, k),
  },
  attention: {
    title: 'Needs attention',
    open: 'Open prompts',
    loading: 'Loading what needs attention',
    forbidden: 'What needs attention needs a role you do not hold.',
    errorTitle: 'What needs attention is not available',
    empty: 'Nothing needs attention',
    emptyBody: 'No agent has a version waiting, feedback to act on or a pending rollout.',
    table: 'Agents that need attention',
    columns: { agent: 'Agent', why: 'Why' },
    openAgent: (agent: string) => `Open prompts for ${agent}`,
    evidence: { off: 'Call counts are off, so the scored-No check is not shown.', unavailable: 'Call-state is not reachable, so running versions and the scored-No check are not shown.' } as Readonly<Record<string, string>>,
    reason: (k: string) => word({ candidate_waiting: 'New version waits', pending_rollout: 'Pending rollout', improve_flagged: 'Marked to improve', scored_no: 'Scored No in review' }, k),
    tone: (k: string): Tone => (k === 'scored_no' ? 'danger' : 'warning'),
  },
};
