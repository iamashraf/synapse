import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { resetAssistantFixture } from '@/api/fixtures/assistant';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';

beforeEach(() => {
  resetAssistantFixture();
  setTransport(fixtureTransport);
  setFixtureUser('admin');
});

/** Chat, then save the proposal by hand, then open its draft. */
const reviewSaved = async () => {
  renderApp('/builder');
  await userEvent.click(await screen.findByRole('button', { name: 'Start chat' }));
  fireEvent.change(await screen.findByRole('textbox', { name: /Message to the assistant/ }), { target: { value: 'freeze first' } });
  await userEvent.click(screen.getByRole('button', { name: 'Send message' }));
  const card = await screen.findByRole('article', {}, { timeout: 5000 });
  await userEvent.click(within(card).getByRole('button', { name: 'Save as draft' }));
  await userEvent.click(await within(card).findByRole('button', { name: 'Review draft' }, { timeout: 5000 }));
  return screen.findByRole('region', { name: 'Draft card-lost' });
};

describe('draft review', () => {
  it('shows the whole saved draft, its revision and that it is not checked yet', { timeout: 15000 }, async () => {
    const review = await reviewSaved();
    expect(await within(review).findByText('Revision 4')).toBeTruthy();
    expect(within(review).getByText('Not checked yet')).toBeTruthy();
    expect(within(review).getByText(/freeze_card/)).toBeTruthy();
    expect(within(review).getByText(/Approving and activating it is not in the console yet/)).toBeTruthy();
  });

  it('submits the draft as a candidate with a click and says it is not live', { timeout: 15000 }, async () => {
    const seen: string[] = [];
    setTransport((req) => { seen.push(`${req.method} ${req.url}`); return fixtureTransport(req); });
    const review = await reviewSaved();
    await within(review).findByText('Revision 4');
    await userEvent.click(within(review).getByRole('button', { name: 'Submit for approval' }));
    expect(await within(review).findByText(/Submitted as candidate v001/)).toBeTruthy();
    expect(seen).toContain('POST /api/studio/drafts/flow/card-lost/submit');
    expect(seen.filter((s) => /approve|activate|publish/.test(s))).toEqual([]);
    expect(within(review).queryByRole('button', { name: 'Submit for approval' })).toBeNull();
  });
});
