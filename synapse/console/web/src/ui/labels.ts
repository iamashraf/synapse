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
const tiers: Readonly<Record<string, string>> = { unverified: 'Not verified', voice_verified: 'Verified by voice', strong_verified: 'Verified', verified: 'Verified' };
/** The server's tiers are unverified and voice_verified and strong_verified. */
export const isVerifiedTier = (tier: string | null): boolean => tier === 'verified' || tier === 'voice_verified' || tier === 'strong_verified';

const agents: Readonly<Record<string, string>> = { front_door: 'Welcome' }; // matches LABELS in synapse/console/flows_api.py
/** An agent's display name; ids with no name of their own read as the server writes them: Lost card. */
export const agentLabel = (id: string): string => agents[id] ?? sentence(id);

export const flowStateLabel = (state: string): string => flowStates[state] ?? sentence(state);
export const stepTypeLabel = (type: string): string => stepTypes[type] ?? sentence(type);
export const tierLabel = (tier: string): string => tiers[tier] ?? sentence(tier);

/** 'v002' is 'v2'. Anything else comes back unchanged. */
export const formatVersion = (version: string): string => {
  const match = /^v0*(\d+)$/.exec(version);
  return match?.[1] === undefined ? version : `v${match[1]}`;
};

const refusals: Readonly<Record<string, string>> = {
  version_candidate: 'This version is still a draft. Publish it first.',
  version_rejected: 'This version was rejected.',
  version_unverified: 'This version has not passed the gate checks.',
  unknown_version: 'This version no longer exists.',
  not_loaded: 'The call service has not loaded this version.',
  not_adopted: 'The call service has not taken up this version.',
  adopt_refused: 'The call service refused this version.',
  not_a_candidate: 'Only a draft can be published, and this version is not a draft.',
  file_changed: 'The version changed after it was saved. Save it again, then publish.',
  call_target_damaged: 'A flow this version calls is damaged in the store. Fix that flow first, then publish.',
  agent_not_active: 'An AI step names an agent that is not live in the studio.',
  validation_failed: 'The flow has errors that the checks found.',
  walk_failed: 'The test walk through the flow failed.',
  graph_engine_off: 'This flow uses flow state, set, routes or a call step, and the graph engine is off.',
  compile_failed: 'The graph engine could not build this flow.',
};

/** Why the server refused a publish or a bind, in plain words. A reason this console does not know says so, never the raw code. */
export const refusalLabel = (reason: string): string => refusals[reason] ?? 'The server refused it and gave a reason this console does not know yet.';

/** The first 8 characters of a checksum, for a table cell; the full value goes in the tooltip. */
export const shortSha = (sha: string): string => sha.slice(0, 8);

/** Dollars: 2 places from $1 or for whole cents, else 4 so small model costs do not show as $0.00. */
export const formatUsd = (v: number): string => `$${v.toFixed(v >= 1 || Math.round(v * 100) / 100 === v ? 2 : 4)}`;
