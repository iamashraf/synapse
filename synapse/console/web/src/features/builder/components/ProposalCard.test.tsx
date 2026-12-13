import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Proposal } from '@/api';
import { renderWithProviders } from '@/test/helpers';
import { ProposalCard } from './ProposalCard';

const proposal = (draftDeps?: Proposal['draftDeps']): Proposal => ({
  id: 'p1', kind: 'agent', name: 'desk', baseRev: null, risk: 'R0', riskRaising: false, status: 'staged', issues: [],
  diff: { changes: [{ id: 'c0', path: 'grants', op: 'add', before: null, after: ['freeze'] }] },
  ...(draftDeps === undefined ? {} : { draftDeps }),
});

describe('ProposalCard draft dependencies', () => {
  it('marks each dependency that is only a draft', () => {
    renderWithProviders(<ProposalCard sid="s" proposal={proposal([{ kind: 'tool', name: 'freeze' }, { kind: 'guardrail', name: 'strict' }])} onDown={() => undefined} />);
    expect(screen.getAllByText('Draft, not live yet')).toHaveLength(2);
    expect(screen.getByText('tool freeze')).toBeTruthy();
  });

  it('shows no chip without draft dependencies', () => {
    renderWithProviders(<ProposalCard sid="s" proposal={proposal([])} onDown={() => undefined} />);
    expect(screen.queryByText('Draft, not live yet')).toBeNull();
  });
});
