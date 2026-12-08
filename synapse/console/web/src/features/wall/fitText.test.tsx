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
    const row = rows.find((r) => r.dataset['callId'] === 'long-text-1');
    if (!row) throw new Error('no long-text-1 row');
    expect(row.querySelector(`[title="${LONG_AGENT}"]`)).toBeTruthy();
    expect(row.querySelector(`[title^="${LONG_STEP}"]`)).toBeTruthy();
    expect(row.querySelector('[title="long-text-1"]')).toBeTruthy();
    const de = rows.find((r) => r.dataset['callId'] === 'long-text-2');
    expect(de?.querySelector('[title="de-line"]')).toBeTruthy();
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

  it('wall: the id is short, the flow cell truncates on one line with the full text in the title, the agent shows whole', async () => {
    const table = await openWall();
    const row = table.getAllByTestId(wallTestIds.row).find((r) => r.dataset['callId'] === 'long-text-1');
    if (!row) throw new Error('no long-text-1 row');
    expect(row.querySelector('[title="long-text-1"]')?.textContent).toBe('long-tex');
    expect(row.querySelector(`[title="${LONG_AGENT}"] .trunc`)).toBeNull();
    expect(row.querySelector(`[title="${LONG_AGENT}"]`)?.textContent).toContain(LONG_AGENT.slice(0, 10));
    expect(row.querySelector('.wall-long.trunc[title*="@"]')).toBeTruthy();
  });

  it('css: no fixed height on boxes, detail values wrap, wall rows stay one line', () => {
    expect(detailCss).toMatch(/overflow-wrap:\s*anywhere/);
    expect(wallCss).not.toMatch(/overflow-wrap/);
    expect(wallCss).toMatch(/\.wall-long\s*\{[^}]*max-width/);
    expect(wallCss).toMatch(/\.wall \.tbl th, \.wall \.tbl td\s*\{[^}]*white-space:\s*nowrap/);
    expect(/[^-]height:\s*[\d.]+px/.test(detailCss + wallCss)).toBe(false);
  });
});
