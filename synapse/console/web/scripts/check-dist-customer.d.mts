export const FORBIDDEN: readonly string[];
export const DEMO_PHONE: readonly string[];
export const CUSTOMER_MARKERS: readonly string[];
export function scanEntries(
  entries: readonly { file: string; text: string }[],
  options?: { demoPhone?: boolean; markers?: readonly string[] },
): string[];
