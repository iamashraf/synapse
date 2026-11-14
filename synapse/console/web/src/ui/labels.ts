/** Plain words for raw API values. The raw value stays in tooltips and aria for support. */

const sentence = (raw: string): string => {
  const text = raw.replace(/[_-]/g, ' ').trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
};

const flowStates: Readonly<Record<string, string>> = { candidate: 'Draft', active: 'Published', retired: 'Retired', rejected: 'Rejected' };
const stepTypes: Readonly<Record<string, string>> = {
  say: 'Say',
  collect: 'Collect',
  agent: 'AI', // "agent" is a person in this product; the AI step is the AI
  confirm: 'Confirm',
  action: 'Action',
  end: 'End',
  escalate: 'Hand to a person',
};
const tiers: Readonly<Record<string, string>> = { unverified: 'Not verified', verified: 'Verified' };

export const flowStateLabel = (state: string): string => flowStates[state] ?? sentence(state);
export const stepTypeLabel = (type: string): string => stepTypes[type] ?? sentence(type);
export const tierLabel = (tier: string): string => tiers[tier] ?? sentence(tier);

/** 'v002' is 'v2'. Anything else comes back unchanged. */
export const formatVersion = (version: string): string => {
  const match = /^v0*(\d+)$/.exec(version);
  return match?.[1] === undefined ? version : `v${match[1]}`;
};
