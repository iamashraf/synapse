import { describe, expect, it } from 'vitest';
import { agentLabel, flowStateLabel, isVerifiedTier, formatVersion, refusalLabel, shortSha, stepTypeLabel, tierLabel } from './labels';

describe('labels', () => {
  it('shows front_door as Welcome and other agent ids in sentence case like the server', () => {
    expect(['front_door', 'lost_card'].map(agentLabel)).toEqual(['Welcome', 'Lost card']);
  });
  it('cuts a sha to 8 characters', () => {
    expect(shortSha('0123456789abcdef')).toBe('01234567');
  });
  it('names flow states', () => {
    expect(['candidate', 'active', 'retired', 'rejected'].map(flowStateLabel)).toEqual(['Draft', 'Published', 'Retired', 'Rejected']);
    expect(flowStateLabel('on_hold')).toBe('On hold');
  });
  it('names step types, the AI as AI', () => {
    expect(['say', 'collect', 'agent', 'confirm', 'action', 'end', 'escalate'].map(stepTypeLabel)).toEqual(['Say', 'Collect', 'AI', 'Confirm', 'Action', 'End', 'Hand to a person']);
    expect(stepTypeLabel('look-up_order')).toBe('Look up order');
  });
  it('names tiers', () => {
    expect(tierLabel('unverified')).toBe('Not verified');
    expect(tierLabel('verified')).toBe('Verified');
    expect(['voice_verified', 'strong_verified'].map(tierLabel)).toEqual(['Verified by voice', 'Verified']);
    expect(['unverified', 'voice_verified', 'strong_verified', 'verified'].map(isVerifiedTier)).toEqual([false, true, true, true]);
    expect([null, 'partly_known'].map(isVerifiedTier)).toEqual([false, false]);
    expect(tierLabel('partly_known')).toBe('Partly known');
  });
  it('shortens version names', () => {
    expect(formatVersion('v002')).toBe('v2');
    expect(formatVersion('v10')).toBe('v10');
    expect(formatVersion('v000')).toBe('v0');
    expect(formatVersion('draft')).toBe('draft');
    expect(formatVersion('v1a')).toBe('v1a');
  });
  it('names refusal reasons in words and never shows an unknown code', () => {
    expect(refusalLabel('version_rejected')).toBe('This version was rejected.');
    expect(refusalLabel('call_target_damaged')).toContain('flow this version calls is damaged');
    expect(refusalLabel('some_new_code')).not.toContain('some_new_code');
    expect(refusalLabel('graph_engine_off')).not.toContain('graph_engine_off');
    expect(refusalLabel('compile_failed')).toBe('The graph engine could not build this flow.');
  });
});
