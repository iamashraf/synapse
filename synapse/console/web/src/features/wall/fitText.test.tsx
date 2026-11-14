import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { LONG_AGENT, LONG_STEP } from '@/api/fixtures/data';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import { wallTestIds } from './testIds';
import detailCss from './detail.css?raw';
import wallCss from './wall.css?raw';

async function openWall() {
  setFixtureUser('supervisor');
  renderApp('/wall');
  return within(await screen.findByRole('table', { name: 'Live calls' }));
}
async function openDetail(id: string) {
  setFixtureUser('supervisor');
  renderApp(`/wall/${id}`);
  await waitFor(() => { expect(screen.queryByRole('status', { name: 'Loading call' })).toBeNull(); expect(screen.getByRole('heading', { level: 1 })).toBeTruthy(); });
}

describe('long-text fixtures', () => {
  it('has the 60-character step and the 40-character agent id', () => {
    expect(LONG_STEP).toHaveLength(60);
    expect(LONG_AGENT).toHaveLength(40);
  });

  it('wall: renders the long rows with the full text in the tooltips', async () => {
    const table = await openWall();
    const rows = table.getAllByTestId(wallTestIds.row);
    const row = rows.find((r) => r.textContent.includes('long-text-1'));
    if (!row) throw new Error('no long-text-1 row');
    expect(row.querySelector(`[title="${LONG_AGENT}"]`)).toBeTruthy();
    expect(row.querySelector(`[title^="${LONG_STEP}"]`)).toBeTruthy();
    expect(row.querySelector('[title="long-text-1"]')).toBeTruthy();
    expect(table.getByText('Kreditkartenverlustmeldungsannahmelinie, card-lost v2')).toBeTruthy();
  });

  it('detail: renders the long call, the 80-character word and the three-sentence turn', async () => {
    await openDetail('long-text-1');
    const log = within(screen.getByRole('log'));
    expect(log.getByText('x'.repeat(80))).toBeTruthy();
    expect(log.getByText(/Afterwards I will order a replacement/)).toBeTruthy();
    expect(screen.getByTestId(wallTestIds.detailStep).textContent).toBe(LONG_STEP);
    expect(document.querySelector(`.detail-step[title="${LONG_STEP}"]`)).toBeTruthy();
  });

  it('detail: copies the full call id', async () => {
    const user = userEvent.setup();
    await openDetail('long-text-1');
    await user.click(screen.getByRole('button', { name: 'Copy call id' }));
    expect(await navigator.clipboard.readText()).toBe('long-text-1');
  });

  it('detail: renders the German-length line label', async () => {
    await openDetail('long-text-2');
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Call on Kreditkartenverlustmeldungsannahmelinie');
  });

  it('css: no fixed height on boxes, values wrap, grid columns have a floor', () => {
    expect(/\.detail-log\s*\{[^}]*max-height/.test(detailCss)).toBe(false);
    expect(/\.detail-log\s*\{[^}]*flex:\s*1/.test(detailCss)).toBe(true);
    expect(detailCss).toMatch(/overflow-wrap:\s*anywhere/);
    expect(detailCss).toMatch(/minmax\(min\(16rem, 100%\), 1fr\)/);
    expect(wallCss).toMatch(/overflow-wrap:\s*anywhere/);
    expect(/[^-]height:\s*[\d.]+px/.test(detailCss + wallCss)).toBe(false);
  });
});
