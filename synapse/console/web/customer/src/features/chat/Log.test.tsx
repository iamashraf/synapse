import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { initial } from '../../state/machine';
import { Log } from './Log';

const withPerson = (agent: string | null) => ({ ...initial, agent, items: [{ id: 's1', from: 'agent' as const, text: 'hello there', secret: false }] });

describe('a person line in the chat log', () => {
  it('says "A person" when no name is known', () => {
    render(<Log state={withPerson(null)} />);
    expect(screen.getByText('A person')).toBeTruthy();
  });
  it('says the name when it is known', () => {
    render(<Log state={withPerson('Sam')} />);
    expect(screen.getByText('Sam, a person')).toBeTruthy();
  });
});
