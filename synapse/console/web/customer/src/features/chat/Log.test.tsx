import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { initial, reduce } from '../../state/machine';
import { mapFrame } from '../../transport/frames';
import { Log } from './Log';

const withPerson = (agent: string | null) => ({ ...initial, agent, items: [{ id: 's1', from: 'agent' as const, text: 'hello there', secret: false }] });

describe('a person line in the chat log', () => {
  it('says "A person" when no name is known', () => {
    render(<Log state={withPerson(null)} />);
    expect(screen.getByText('A person')).toBeTruthy();
  });
  it('says "A person" with a joined name too: the frames carry no name, so a name is only the fallback', () => {
    render(<Log state={withPerson('A colleague')} />);
    expect(screen.getByText('A person')).toBeTruthy();
  });
  it('shows a person frame from the stream as "A person"', () => {
    const [event] = mapFrame('message', JSON.stringify({ seq: 0, role: 'person', text: 'hello there', ts: 'x' }));
    expect(event).toMatchObject({ type: 'message', id: 's0', from: 'agent' });
    render(<Log state={reduce(reduce(initial, { type: 'started', ref: 'ab12cd34', channel: 'chat' }), event as never)} />);
    expect(screen.getByText('A person')).toBeTruthy();
    expect(screen.getByText('hello there')).toBeTruthy();
  });
});
