import type { RoutingMode } from './routing';

/** Every string of the Routing panel. */
export const routing = {
  title: 'Call routing',
  lead: 'How the system picks a person for a call it hands to staff. Applies to the whole system.',
  legend: 'Routing mode',
  current: 'Current',
  modes: {
    0: { name: 'Round robin', text: 'Offers go out the existing way: the next free agent in turn. This is the default.' },
    1: { name: 'Rules', text: 'Your routing rules decide who gets the offer, for example by skill or line.' },
    2: { name: 'Scored, rules as fallback', text: 'Agents are ranked by a score. If scoring has no answer, the rules decide.' },
  } satisfies Record<RoutingMode, { name: string; text: string }>,
  lastChange: (by: string, at: string) => `Last changed by ${by} on ${at}.`,
  neverChanged: 'Not changed yet: this is the default.',
  change: 'Change routing mode',
  same: 'Pick a different mode first.',
  confirmTitle: 'Change routing mode?',
  consequence: (from: string, to: string) => `Routing changes from ${from} to ${to}. It applies to the next call handed to staff.`,
  confirm: (to: string) => `Switch to ${to}`,
  saved: (to: string) => `Routing mode is now ${to}.`,
  alreadySet: (to: string) => `Someone else already set ${to}. Nothing to change.`,
  loading: 'Loading routing mode',
  loadFailed: { title: 'Could not read the routing mode.', body: 'Check your connection, then try again.' },
  forbidden: { title: 'You cannot see this setting.', body: 'Only supervisors and administrators can.' },
  stale: { title: 'Could not refresh.', body: 'This may be out of date. Try again.' },
  retry: 'Try again',
  conflict: { title: 'Someone else changed the routing mode first.', body: 'Your change was not saved. The current setting is shown. Check it, then choose again.' },
  problems: {
    refused: { title: 'The server refused that value.', body: 'The mode was not changed. Reload the page and try again.' },
    forbidden: { title: 'You are not allowed to change this.', body: 'Ask a supervisor or an administrator.' },
    signedOut: { title: 'You are signed out.', body: 'Sign in again, then change the mode.' },
    network: { title: 'Could not reach the server.', body: 'The mode was not changed. Try again.' },
    other: { title: 'Could not change the routing mode.', body: 'The mode was not changed. Try again.' },
  },
} as const;
