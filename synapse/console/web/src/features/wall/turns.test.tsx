import { screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderWithProviders } from '@/test/helpers';
import { TurnsPanel, firstAudioSummary } from './TurnsPanel';
import { callTurnsEndpoint } from './turnsQueries';

const ID = 'a'.repeat(32);
const rows = [
  { seq: 1, at: '2026-12-01T10:00:02Z', end_of_turn_s: 0.71, first_audio_s: 1.25, stt_s: [0.31], llm_ttft_s: [0.8, 0.4], tts_ttfb_s: [0.12] },
  { seq: 3, at: null, end_of_turn_s: null, first_audio_s: null, stt_s: [], llm_ttft_s: [0.5], tts_ttfb_s: [] },
];
const answer = (body: unknown, status = 200) => { setTransport(() => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } }))); };

function row(seq: string): HTMLElement {
  const found = screen.getAllByTestId('call-turns-row').find((r) => r.dataset['seq'] === seq);
  if (!found) throw new Error(`no row ${seq}`);
  return found;
}

beforeEach(() => { setTransport(fixtureTransport); setFixtureUser('supervisor'); });

describe('turns panel', () => {
  it('lists a row per turn with seconds under unit headers, each model request, and a dash for nothing measured', async () => {
    answer({ call_id: ID, items: rows });
    renderWithProviders(<TurnsPanel callId={ID} />);
    const table = await screen.findByRole('table', { name: 'Turn timings' });
    for (const h of ['Time', 'End-of-turn wait (s)', 'Turn decision to first audio (s)', 'Speech to text (s)', 'Model first token (s)', 'Voice first audio (s)']) {
      expect(within(table).getByRole('columnheader', { name: h })).toBeTruthy();
    }
    expect(screen.getAllByTestId('call-turns-row').map((r) => r.dataset['seq'])).toEqual(['1', '3']);
    const first = row('1');
    const second = row('3');
    expect(within(first).getByText('0.71')).toBeTruthy();
    expect(within(first).getByText('1.25')).toBeTruthy();
    expect(within(first).getByText('0.80 + 0.40')).toBeTruthy();
    expect(within(second).getByText('Unknown')).toBeTruthy();
    expect(within(second).getAllByText('-')).toHaveLength(5);
    expect(screen.getByTestId('call-turns-summary').textContent).toBe('2 turns. First audio: median 1.25 s, slowest 1.25 s.');
  });

  it('says so when no turn has a first-audio gap', async () => {
    answer({ call_id: ID, items: [rows[1]] });
    renderWithProviders(<TurnsPanel callId={ID} />);
    expect((await screen.findByTestId('call-turns-summary')).textContent).toBe('1 turn. No first audio measured (a chat turn has none).');
  });

  it('has loading, empty, error and forbidden states', async () => {
    answer({ call_id: ID, items: [] });
    const first = renderWithProviders(<TurnsPanel callId={ID} />);
    expect(screen.getByRole('status', { name: 'Loading turn timings' })).toBeTruthy();
    expect(await screen.findByTestId('call-turns-empty')).toBeTruthy();
    first.unmount();
    answer({ error: { code: 'dependency_down', message: 'x' } }, 503);
    const second = renderWithProviders(<TurnsPanel callId={'b'.repeat(32)} />);
    expect(await screen.findByTestId('call-turns-error', undefined, { timeout: 4000 })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
    second.unmount();
    answer({ error: { code: 'forbidden', message: 'x' } }, 403);
    renderWithProviders(<TurnsPanel callId={'c'.repeat(32)} />);
    expect(await screen.findByText('Turn timings are visible to supervisors.')).toBeTruthy();
  });

  it('polls a live call every 30 s and never an ended one', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let n = 0;
    setTransport(() => { n += 1; return Promise.resolve(new Response(JSON.stringify({ call_id: ID, items: [] }), { status: 200, headers: { 'content-type': 'application/json' } })); });
    try {
      const ended = renderWithProviders(<TurnsPanel callId={ID} live={false} />);
      await screen.findByTestId('call-turns-empty');
      await vi.advanceTimersByTimeAsync(95000);
      expect(n).toBe(1);
      ended.unmount();
      n = 0;
      renderWithProviders(<TurnsPanel callId={'b'.repeat(32)} live />);
      await screen.findByTestId('call-turns-empty');
      await vi.advanceTimersByTimeAsync(95000);
      expect(n).toBeGreaterThanOrEqual(3);
    } finally { vi.useRealTimers(); }
  });

  it('rejects a value that is not a number instead of rendering it', () => {
    expect(() => callTurnsEndpoint.parse({ call_id: ID, items: [{ ...rows[0], stt_s: ['my PIN 4821'] }] })).toThrow();
  });

  it('shows each turn its model input tokens, the cached share and any cache write, and a dash for a turn with none', async () => {
    answer({ call_id: ID, items: [
      { ...rows[0], input_tokens: 120, cache_read_tokens: 2048, cache_creation_tokens: 96 },
      rows[1],
      { ...rows[1], seq: 5, input_tokens: 40, cache_read_tokens: 0, cache_creation_tokens: 0 },
    ] });
    renderWithProviders(<TurnsPanel callId={ID} />);
    const table = await screen.findByRole('table', { name: 'Turn timings' });
    expect(within(table).getByRole('columnheader', { name: 'Model input (tokens)' })).toBeTruthy();
    expect(within(row('1')).getByText('2,264 · 90% cached · 96 written')).toBeTruthy();
    expect(within(row('3')).getAllByText('-')).toHaveLength(5);
    expect(within(row('5')).getByText('40 · 0% cached')).toBeTruthy();
  });

  it('puts a marker row where the context was compacted or cut, by time, in the time cell', async () => {
    answer({
      call_id: ID,
      items: [rows[0], { ...rows[1], at: '2026-12-01T10:00:20Z' }],
      context: [{ at: '2026-12-01T10:00:05Z', kind: 'compacted' }, { at: null, kind: 'truncated' }],
    });
    renderWithProviders(<TurnsPanel callId={ID} />);
    const table = await screen.findByRole('table', { name: 'Turn timings' });
    const order = within(table).getAllByRole('row').slice(1).map((r) => r.dataset['seq'] ?? r.textContent);
    expect(order).toEqual(['1', expect.stringContaining('Context summarised'), '3', expect.stringContaining('Context cut')]);
    const [first] = screen.getAllByTestId('call-turns-context');
    expect(first?.querySelector('td')?.textContent).toContain('Context summarised');
  });

  it('rejects a marker outside the closed set', () => {
    expect(() => callTurnsEndpoint.parse({ call_id: ID, items: [], context: [{ at: null, kind: 'my PIN 4821' }] })).toThrow();
  });

  it('takes the median of an even count as the mean of the middle two', () => {
    const t = (s: number | null) => ({ seq: 0, at: null, endOfTurnS: null, firstAudioS: s, sttS: [], llmTtftS: [], ttsTtfbS: [] });
    expect(firstAudioSummary([t(4), t(1), t(null), t(2), t(3)])).toEqual({ median: 2.5, slowest: 4 });
    expect(firstAudioSummary([t(null)])).toBeNull();
  });
});
