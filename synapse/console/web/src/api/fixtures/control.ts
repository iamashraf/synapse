/**
 * Fixture mode controls: which fake user is signed in, and how slow the fake server is.
 * Used by the role switcher and by tests. Nothing here ships in a normal build.
 */
export type FixtureUserKey = 'agent' | 'supervisor' | 'admin' | 'admin+supervisor' | 'agent+supervisor' | 'superuser';

export const fixtureUserKeys: readonly FixtureUserKey[] = ['agent', 'supervisor', 'admin', 'admin+supervisor', 'agent+supervisor', 'superuser'];

export function isUserKey(value: string | null): value is FixtureUserKey {
  return fixtureUserKeys.some((key) => key === value);
}

/** `?as=supervisor` picks the first user. Without it the agent signs in. */
function initialUser(): FixtureUserKey {
  const requested = new URLSearchParams(window.location.search).get('as');
  return isUserKey(requested) ? requested : 'agent';
}

let currentUser: FixtureUserKey = initialUser();
const listeners = new Set<() => void>();

export function getFixtureUser(): FixtureUserKey {
  return currentUser;
}

export function setFixtureUser(key: FixtureUserKey): void {
  currentUser = key;
  listeners.forEach((listener) => {
    listener();
  });
}

export function subscribeFixtureUser(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

const DEFAULT_LATENCY_MS = 150;
const SLOW_EXTRA_MS = 1500;

let latencyMs = DEFAULT_LATENCY_MS;

export function setFixtureLatency(ms: number): void {
  latencyMs = ms;
}

export function fixtureLatency(slow: boolean): number {
  return latencyMs + (slow ? SLOW_EXTRA_MS : 0);
}

/** The studio lines the fake studio offers the Caller simulator. None unless a test sets some. */
let studioLineRows: readonly { readonly id: string; readonly label: string; readonly number: string | null; readonly flow: string; readonly version: string; readonly test_only: boolean }[] = [];

export function setFixtureStudioLines(rows: typeof studioLineRows): void {
  studioLineRows = rows;
}

export function fixtureStudioLines(): typeof studioLineRows {
  return studioLineRows;
}
