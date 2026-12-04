import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { App } from './App';
import { fakeTransport } from './test/fakeTransport';
import { mapFrame } from './transport/frames';

// Citations are for staff. The server sends the customer none (call-state chat_routes.py); the page also shows none if one arrives.
const grounding = { status: 'answered', sources: [{ document: 'International payment fees', heading_path: 'Fees > SWIFT', effective_date: '2026-01-01' }] };

describe('no citation on the customer page', () => {
  it('drops grounding from a frame and shows no source', () => {
    const [m] = mapFrame('message', JSON.stringify({ seq: 2, role: 'assistant', text: 'It costs 15 pounds.', ts: 'x', grounding }));
    expect(m).toEqual({ type: 'message', id: 's2', from: 'assistant', text: 'It costs 15 pounds.' });
    const fake = fakeTransport();
    render(<App transport={fake.transport} />);
    fake.open('chat');
    if (!m) throw new Error('no frame');
    fake.emit(m);
    expect(screen.getByText('It costs 15 pounds.', { selector: '.b' })).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: 'Sources' })).toBeNull();
    expect(document.body).not.toHaveTextContent('International payment fees');
  });
});
