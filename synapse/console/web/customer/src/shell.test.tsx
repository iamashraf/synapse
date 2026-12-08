import { act, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { App } from './App';
import DemoPhonePanel from './features/phone/DemoPhonePanel';
import { fakeTransport } from './test/fakeTransport';
import { ErrorBoundary } from './ui/ErrorBoundary';
import { createRealTransport } from './transport/realTransport';
import { createFixtureTransport, fixtureDemoPhone } from './transport/fixtureTransport';
import { createTransport, loadDemoPhone } from './transport';
import tokens from './styles/tokens.css?raw';
import caller from './styles/caller.css?raw';

describe('error boundary', () => {
  it('shows one fixed line and never the error text', () => {
    const Boom = () => {
      throw new Error('SECRET INTERNALS 4821');
    };
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    render(<ErrorBoundary><Boom /></ErrorBoundary>);
    expect(screen.getByRole('alert')).toHaveTextContent('Something went wrong on this page. Reload the page to start again.');
    expect(document.body.textContent).not.toContain('SECRET INTERNALS');
  });
});

describe('demo phone', () => {
  it('is absent from the page by default, even while a code is expected and a phone is supplied', () => {
    const fake = fakeTransport();
    render(<App transport={fake.transport} demoPhone={fixtureDemoPhone} />);
    fake.open('chat');
    fake.emit({ type: 'expect', kind: 'code' });
    expect(screen.queryByText(/Demo phone/)).not.toBeInTheDocument();
    expect(screen.getByLabelText(/One-time code/)).toBeInTheDocument();
  });
  it('the build flag is off in tests, so no phone is loaded', async () => {
    expect(await loadDemoPhone()).toBeUndefined();
  });
  it('the panel is read-only: it shows the code and the last 2 digits, then drops the code on unmount', async () => {
    const { unmount } = render(<DemoPhonePanel phone={fixtureDemoPhone} />);
    expect(await screen.findByText('482913')).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Demo phone (not shown in production)' })).toHaveTextContent('number ending 42');
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    unmount();
    expect(document.body.textContent).not.toContain('482913');
  });
  it('the panel shows nothing but a note when no code has been sent', async () => {
    render(<DemoPhonePanel phone={{ read: () => Promise.resolve(undefined) }} />);
    expect(await screen.findByText('No code has been sent yet.')).toBeInTheDocument();
  });
  it('the real transport has no phone member and the default entry builds the fixture only under VITE_FIXTURES', async () => {
    const real = createRealTransport();
    expect(Object.keys(real).some((k) => /phone|demo/i.test(k))).toBe(false);
    expect(Object.keys(await createTransport()).some((k) => /phone|demo/i.test(k))).toBe(false);
    expect(Object.keys(createFixtureTransport()).some((k) => /phone|demo/i.test(k))).toBe(false);
  });
});

describe('design rules', () => {
  it('controls are at least 44px (2.75rem) and the density override is gone', () => {
    expect(tokens).toMatch(/--ctl-h:\s*2\.75rem/);
    expect(tokens).not.toMatch(/data-density/);
    expect(caller).toMatch(/min-height:2\.75rem/);
  });
  it('sizes in rem, so the page follows the text size (1px hairlines and shadows may stay)', () => {
    const px = (css: string) => css.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(box-shadow|--shadow-pop):[^;}]*/g, '').match(/(?<![\w.])\d*\.?\d+px/g)?.filter((v) => v !== '1px') ?? [];
    expect([...px(tokens), ...px(caller)]).toEqual([]);
  });
  it('keeps the focus ring for keyboard focus but not on programmatic focus targets (tabIndex -1)', () => {
    expect(caller).toMatch(/(^|\n):focus-visible\{outline:0\.125rem solid var\(--focus\)/);
    expect(caller).toMatch(/\[tabindex="-1"\]:focus-visible\{outline:none\}/);
  });
  it('honours reduced motion', () => {
    expect(caller).toMatch(/prefers-reduced-motion:\s*reduce/);
  });
  it('has a skip link, a language, a title and landmarks', () => {
    const fake = fakeTransport();
    render(<App transport={fake.transport} />);
    expect(screen.getByRole('link', { name: 'Skip to content' })).toHaveAttribute('href', '#main');
    expect(screen.getByRole('main')).toHaveAttribute('id', 'main');
    expect(screen.getAllByRole('banner').length).toBeGreaterThan(0);
    expect(screen.getByRole('contentinfo')).toBeInTheDocument();
    expect(document.title).toBe('Help centre - Synapse Bank');
  });
});

describe('fixture transport', () => {
  it('refuses a second start (switching must never call start again)', async () => {
    const f = createFixtureTransport({ delay: 0 });
    await f.start('chat', 'main');
    await expect(f.start('call', 'main')).rejects.toThrow();
  });
  it('a wrong code spends tries and the third is dead', async () => {
    const f = createFixtureTransport({ delay: 0 });
    const seen: string[] = [];
    f.subscribe((e) => { if (e.type === 'secret_error') seen.push(`${e.reason}${String(e.attemptsLeft ?? '')}`); });
    await f.start('chat', 'main');
    for (let i = 0; i < 3; i++) await f.submitSecret('code', '000000');
    expect(seen).toEqual(['wrong2', 'wrong1', 'dead']);
  });
  it('its transcript is the fixture log with placeholders only', async () => {
    const f = createFixtureTransport({ delay: 0 });
    await f.start('chat', 'main');
    await f.submitSecret('dob', '1990-04-02');
    expect(await (await f.download()).text()).toContain('[date of birth withheld]');
    expect(await (await f.download()).text()).not.toContain('1990');
  });
  it('the call path reaches live with a voice match', async () => {
    vi.useFakeTimers();
    const f = createFixtureTransport({ delay: 10 });
    const seen: string[] = [];
    f.subscribe((e) => { seen.push(e.type === 'call' ? e.state : e.type === 'verification' ? e.tier : e.type); });
    await f.start('call', 'main');
    await act(() => vi.advanceTimersByTimeAsync(100));
    vi.useRealTimers();
    expect(seen).toEqual(expect.arrayContaining(['started', 'mic', 'connecting', 'live', 'voice_verified']));
  });
});
