import { createRealTransport } from './realTransport';
import type { CallerTransport, DemoPhone } from './types';

/** The fixture transport is imported only under VITE_FIXTURES, so a production build drops it. */
export async function createTransport(): Promise<CallerTransport> {
  if (import.meta.env.VITE_FIXTURES === '1') return (await import('./fixtureTransport')).createFixtureTransport();
  return createRealTransport();
}

/** The demo phone exists only in a build with VITE_DEMO_PHONE=1, and it is never a member of the transport. */
export async function loadDemoPhone(): Promise<DemoPhone | undefined> {
  if (import.meta.env.VITE_DEMO_PHONE !== '1') return undefined;
  if (import.meta.env.VITE_FIXTURES === '1') return (await import('./fixtureTransport')).fixtureDemoPhone;
  return (await import('./demoPhone')).createDemoPhone();
}
