import { cleanup, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { request, endpoints, setTransport } from '@/api';
import { fixtureGraph, fixtureLatest } from '@/api/fixtures/data';
import { fixtureTransport } from '@/api/fixtures/transport';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import type * as canvas from '../canvas';

// A node drag cannot run in jsdom: the canvas gets a button that reports the same callbacks, and its layout is printed.
vi.mock('../canvas', async (importOriginal) => {
  const real = await importOriginal<typeof canvas>();
  return {
    ...real,
    FlowCanvas: (props: Parameters<typeof real.FlowCanvas>[0]) => (
      <>
        <real.FlowCanvas {...props} />
        <button type="button" onClick={() => { props.onMoveNode?.(props.graph.start, { x: 777, y: 555 }); props.onMoveEnd?.(); }}>drag start step</button>
        <output aria-label="layout">{JSON.stringify(props.layout)}</output>
      </>
    ),
  };
});

const path = '/flows/card-lost?version=v003';
const layoutOf = () => screen.getByLabelText('layout').textContent;
const mount = async (user: 'admin' | 'supervisor' = 'admin', at = path) => {
  setFixtureUser(user);
  renderApp(at);
  await screen.findByRole('group', { name: 'Flow canvas' });
};
const remount = async (user: 'admin' | 'supervisor' = 'admin', at = path) => { cleanup(); await mount(user, at); };

describe('the layout a user keeps in this browser', () => {
  beforeEach(() => { window.localStorage.clear(); });

  it('opens with the tidied positions after a Tidy on a read-only version', async () => {
    const old = '/flows/card-lost?version=v001';
    await mount('admin', old);
    const first = layoutOf();
    await userEvent.click(screen.getByRole('button', { name: /^Tidy/ }));
    const tidied = layoutOf();
    expect(tidied).not.toBe(first);
    await remount('admin', old);
    expect(layoutOf()).toBe(tidied);
  });

  it('keeps a drag on an editable version', async () => {
    await mount();
    await userEvent.click(screen.getByRole('button', { name: 'drag start step' }));
    const moved = layoutOf();
    expect(moved).toContain('"x":777');
    await remount();
    expect(layoutOf()).toBe(moved);
  });

  it('writes an undo back to the first layout, so a remount does not bring the tidied one back', async () => {
    await mount();
    const first = layoutOf();
    await userEvent.click(screen.getByRole('button', { name: /^Tidy/ }));
    expect(layoutOf()).not.toBe(first);
    await userEvent.click(screen.getByRole('button', { name: 'Undo, Ctrl+Z' }));
    expect(layoutOf()).toBe(first);
    await remount();
    expect(layoutOf()).toBe(first);
  });
});

describe('what a save sends', () => {
  beforeEach(() => { window.localStorage.clear(); });
  const spy = () => {
    const bodies: unknown[] = [];
    setTransport((req) => { if (req.method === 'POST' && req.url.endsWith("/drafts")) bodies.push(JSON.parse(String(req.body))); return fixtureTransport(req); });
    return bodies;
  };
  const addSay = async () => {
    await userEvent.click(await screen.findByRole('button', { name: 'Add step' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Add step: Say' }));
  };

  it('a draft save carries the layout', async () => {
    const bodies = spy();
    await mount();
    await userEvent.click(screen.getByRole('button', { name: 'drag start step' }));
    await addSay();
    await userEvent.click(screen.getByRole('button', { name: 'Save draft' }));
    await waitFor(() => { expect(bodies).toHaveLength(1); });
    expect((bodies[0] as { layout: Record<string, unknown> }).layout).toMatchObject({});
    expect(Object.keys((bodies[0] as { layout: Record<string, unknown> }).layout).length).toBeGreaterThan(0);
  });

  it('"Save mine" sends the newest version and its sha as the base', async () => {
    const bodies = spy();
    await mount();
    await addSay();
    await request(endpoints.createDraft, { params: { name: 'card-lost' }, body: { graph: fixtureGraph('card-lost'), base: { version: 'v003', sha256: 'x' } } });
    await userEvent.click(screen.getByRole('button', { name: 'Save draft' }));
    const newest = fixtureLatest('card-lost');
    expect(newest?.version).toBe('v004');
    await userEvent.click(await screen.findByRole('button', { name: 'Save mine as v5 and compare' }));
    await waitFor(() => { expect(bodies.length).toBeGreaterThan(2); });
    expect((bodies.at(-1) as { base: unknown }).base).toEqual({ version: 'v004', sha256: newest?.sha256 });
  });
});
