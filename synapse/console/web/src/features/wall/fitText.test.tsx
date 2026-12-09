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
  await screen.findAllByTestId(wallTestIds.row);
  return within(screen.getByRole('region', { name: 'Live calls' }));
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

  it('wall: a long agent name and a long line show whole, wrapping inside the row', async () => {
    const wall = await openWall();
    const rows = wall.getAllByTestId(wallTestIds.row);
    const row = rows.find((r) => r.dataset['callId'] === 'long-text-1');
    if (!row) throw new Error('no long-text-1 row');
    expect(row.textContent).toContain("Lost card and fraud disputes agent prime"); // the 40-character id, in plain words
    expect(row.querySelector('.trunc')).toBeNull();
    expect(rows.find((r) => r.dataset['callId'] === 'long-text-2')?.textContent).toContain('de-line');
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

  it('css: no fixed height on boxes, detail values and wall rows wrap', () => {
    expect(detailCss).toMatch(/overflow-wrap:\s*anywhere/);
    expect(wallCss).toMatch(/\.wall \{[^}]*overflow-wrap:\s*break-word/);
    expect(/[^-]height:\s*[\d.]+px/.test(detailCss + wallCss)).toBe(false);
  });
});
