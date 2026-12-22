import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { focusManager } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureSaveRetrieval } from '@/api/fixtures/data';
import { setTransport } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { toBody } from './problem';

const panel = async (name: string) => within(await screen.findByRole('region', { name }));
const d = { topK: '3', temperature: '', topP: '', minScore: '' };

describe('policy settings form checks', () => {
  it.each([
    [{ topK: '0' }, /whole number from 1 to 6/], [{ topK: '7' }, /whole number/], [{ topK: '2.5' }, /whole number/], [{ topK: '' }, /whole number/],
    [{ temperature: '1.1' }, /Temperature/], [{ temperature: '-1' }, /Temperature/], [{ topP: '0' }, /Top-p/], [{ topP: '2' }, /Top-p/],
    [{ temperature: '0.5', topP: '0.5' }, /not both/], [{ minScore: '2' }, /match score/],
  ])('refuses %j', (over, text) => {
    const out = toBody({ ...d, ...over }, true);
    expect('problem' in out && out.problem).toMatch(text);
  });
  it('accepts the edges', () => {
    expect('body' in toBody({ ...d, topK: '6', temperature: '1' }, true)).toBe(true);
    expect('body' in toBody({ ...d, topK: '1', temperature: '0' }, true)).toBe(true);
    expect('body' in toBody({ ...d, topP: '1' }, true)).toBe(true);
  });
  it('sends neither sampler to a model that refuses them, even one an old file still holds', () => {
    expect(toBody({ ...d, temperature: '0.3', topP: '0.9' }, false)).toEqual({ body: { top_k: 3, temperature: null, top_p: null, min_score: null } });
  });
});

describe('policies page', () => {
  it('shows each scope with its values and saves a change', async () => {
    setFixtureUser('admin');
    renderApp('/policies');
    await screen.findByRole('heading', { level: 1, name: 'Answer search' });
    const p = await panel('General help');
    await userEvent.clear(p.getByRole('textbox', { name: /Passages per answer/ }));
    await userEvent.type(p.getByRole('textbox', { name: /Passages per answer/ }), '5');
    await userEvent.click(p.getByRole('button', { name: 'Save settings for General help' }));
    expect(await screen.findByText('General help settings saved.')).toBeTruthy();
    await waitFor(async () => { expect((await panel('General help')).getByRole<HTMLInputElement>('textbox', { name: /Passages per answer/ }).value).toBe('5'); });
  });

  it('does not offer temperature or top-p when the model refuses them', async () => {
    setFixtureUser('admin');
    renderApp('/policies');
    const p = await panel('General help');
    expect(p.queryByRole('textbox', { name: /Temperature/ })).toBeNull();
    expect(p.queryByRole('textbox', { name: /Top-p/ })).toBeNull();
  });

  it('says what is wrong before sending an out-of-range value', async () => {
    setFixtureUser('admin');
    renderApp('/policies');
    const p = await panel('General help');
    await userEvent.clear(p.getByRole('textbox', { name: /Passages per answer/ }));
    await userEvent.type(p.getByRole('textbox', { name: /Passages per answer/ }), '9');
    await userEvent.click(p.getByRole('button', { name: 'Save settings for General help' }));
    expect((await p.findByRole('alert')).textContent).toMatch(/must be a whole number from 1 to 6/);
  });

  it('says citations are always required and offers no switch', async () => {
    setFixtureUser('admin');
    renderApp('/policies');
    await panel('Products loans');
    expect(screen.queryByRole('combobox', { name: 'Citations' })).toBeNull();
    expect(screen.getByText(/Citations are always required/)).toBeTruthy();
  });

  it('is not offered to a supervisor', async () => {
    setFixtureUser('supervisor');
    renderApp('/policies');
    await waitFor(() => { expect(screen.queryByRole('region', { name: 'General help' })).toBeNull(); });
  });

  it('follows a copy another admin saved while the form is clean, and keeps an edited form', async () => {
    setFixtureUser('admin');
    renderApp('/policies');
    const topK = async (name: string) => (await panel(name)).getByRole<HTMLInputElement>('textbox', { name: /Passages per answer/ });
    expect((await topK('General help')).value).toBe('3');
    await userEvent.clear(await topK('Products loans'));
    await userEvent.type(await topK('Products loans'), '2');
    const same = { temperature: null, top_p: null, min_score: null };
    fixtureSaveRetrieval('general_help', { ...same, top_k: 5 });
    fixtureSaveRetrieval('products_loans', { ...same, top_k: 6 });
    act(() => { focusManager.setFocused(false); focusManager.setFocused(true); });
    await waitFor(async () => { expect((await topK('General help')).value).toBe('5'); });
    expect((await topK('Products loans')).value).toBe('2');
  });

  it('says a role without access cannot read the settings, instead of "could not load"', async () => {
    setFixtureUser('admin');
    setTransport((r) => (r.url.startsWith('/api/retrieval/settings') ? Promise.resolve(new Response('{}', { status: 403 })) : fixtureTransport(r)));
    renderApp('/policies');
    expect(await screen.findByText(/cannot read the answer search settings/)).toBeTruthy();
  });
});
