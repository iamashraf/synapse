import { createContext, useContext, type ReactNode } from 'react';

/**
 * Places a screen leaves open for another feature to fill. Features never import each other (architecture.test.ts), so the
 * app layer supplies the content once and the screen renders it only when it is given.
 */
export interface Slots {
  /** The flow editor's "How it is doing" panel for an agent step. */
  readonly agentInsights?: (agent: string) => ReactNode;
  /** The Home "Needs attention" card. */
  readonly needsAttention?: ReactNode;
  /** A studio flow version's steps, read only, on its Workflows page. */
  readonly studioFlow?: (flow: string, version: string) => ReactNode;
}

const SlotsContext = createContext<Slots>({});
export const SlotsProvider = SlotsContext.Provider;
export const useSlots = (): Slots => useContext(SlotsContext);
