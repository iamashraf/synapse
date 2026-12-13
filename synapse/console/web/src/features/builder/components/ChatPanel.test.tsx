import { screen } from '@testing-library/react';
import type { UseQueryResult } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';
import type { ChatMessages } from '@/api';
import { renderWithProviders } from '@/test/helpers';
import { ChatPanel } from './ChatPanel';

const thread = { data: { items: [], dropped: 0 } } as unknown as UseQueryResult<ChatMessages>;
const show = (promoteOrder?: { kind: string; name: string }[]) =>
  renderWithProviders(<ChatPanel sid="s" thread={thread} onDown={() => undefined} {...(promoteOrder === undefined ? {} : { promoteOrder })} />);

describe('ChatPanel promote order', () => {
  it('lists the accepted drafts in order when two or more are accepted', () => {
    show([{ kind: 'tool', name: 'freeze' }, { kind: 'agent', name: 'desk' }]);
    expect(screen.getByText('Promote in this order')).toBeTruthy();
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(['tool Untrusted text: freeze', 'agent Untrusted text: desk']);
  });

  it('shows nothing for a single accepted draft', () => {
    show([{ kind: 'tool', name: 'freeze' }]);
    expect(screen.queryByText('Promote in this order')).toBeNull();
  });
});
