import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { App } from './App';
import { fakeTransport } from './test/fakeTransport';
import { mapFrame } from './transport/frames';

const SRC = { passage_id: 'fees#2', document: 'International payment fees', heading_path: 'International payment fees > SWIFT', effective_date: '2026-01-01' };
const frame = (body: unknown) => mapFrame('message', JSON.stringify({ seq: 2, role: 'assistant', text: 'A SWIFT payment costs 15 pounds.', ts: 'x', ...(body as object) }));

describe('grounding frames', () => {
  it('carries a valid grounding and drops a malformed one', () => {
    const ok = frame({ grounding: { status: 'answered', gate_score: 0.9, sources: [SRC, { document: 3 }] } });
    expect(ok).toEqual([{ type: 'message', id: 's2', from: 'assistant', text: 'A SWIFT payment costs 15 pounds.',
      grounding: { status: 'answered', sources: [{ document: SRC.document, headings: [SRC.heading_path], effectiveDate: '2026-01-01' }] } }]);
    expect(frame({ grounding: { status: 'bogus', sources: [] } })[0]).not.toHaveProperty('grounding');
    expect(frame({})[0]).not.toHaveProperty('grounding');
  });
  it('lists each document once, in order of its first passage, with every cited heading', () => {
    const p = (document: string, heading_path: string, effective_date = '2026-01-01') => ({ document, heading_path, effective_date });
    const [m] = frame({ grounding: { status: 'answered', sources: [
      p('Fees', 'Fees > SWIFT'), p('Limits', 'Limits > Daily'), p('Fees', 'Fees > SEPA'), p('Fees', 'Fees > SWIFT'), p('Fees', 'Fees > Old', '2025-01-01')] } });
    expect(m).toMatchObject({ grounding: { sources: [
      { document: 'Fees', headings: ['Fees > SWIFT', 'Fees > SEPA'], effectiveDate: '2026-01-01' },
      { document: 'Limits', headings: ['Limits > Daily'], effectiveDate: '2026-01-01' },
      { document: 'Fees', headings: ['Fees > Old'], effectiveDate: '2025-01-01' }] } }); // another version of a document is another source
  });
});

describe('grounding in the chat', () => {
  function chat() {
    const fake = fakeTransport();
    render(<App transport={fake.transport} />);
    fake.open('chat');
    return fake;
  }
  it('shows the cited sources under a grounded answer', () => {
    const fake = chat();
    fake.emit({ type: 'message', id: 's1', from: 'assistant', text: 'A SWIFT payment costs 15 pounds.',
      grounding: { status: 'answered', sources: [{ document: SRC.document, headings: [SRC.heading_path, 'International payment fees > SEPA'], effectiveDate: '2026-01-01' }] } });
    const list = screen.getByRole('list', { name: 'Sources' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(1);
    const item = within(list).getByRole('listitem');
    expect(item).toHaveAttribute('title', `${SRC.heading_path}\nInternational payment fees > SEPA`);
    // the headings reach a screen reader too (a title alone does not): visually hidden text inside the item
    expect(item).toHaveTextContent(`sections: ${SRC.heading_path}; International payment fees > SEPA`);
    expect(within(item).getByText(/sections:/).className).toBe('sr');
    expect(list).toHaveTextContent('effective 1 January 2026');
    expect(screen.queryByText('Not in my sources')).toBeNull();
  });
  it('says so when the answer is not in the sources', () => {
    const fake = chat();
    fake.emit({ type: 'message', id: 's1', from: 'assistant', text: "Sorry, I don't have that.", grounding: { status: 'refused_below_floor', sources: [] } });
    expect(screen.getByText('Not in my sources')).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: 'Sources' })).toBeNull();
  });
  it('shows nothing extra without grounding', () => {
    const fake = chat();
    fake.emit({ type: 'message', id: 's1', from: 'assistant', text: 'Hello.' });
    expect(screen.queryByRole('list', { name: 'Sources' })).toBeNull();
    expect(screen.queryByText('Not in my sources')).toBeNull();
  });
});
