import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import { Markdown } from './Markdown.tsx';
import { Player } from './Player.tsx';
import type { Demo, Manifest } from './types.ts';

const demo: Demo = {
  slug: 'one', title: 'One', promise: 'It shows one thing.', area: 'A', duration: 100, durationSource: 'ffprobe',
  video: 'one/one-demo.mp4',
  chapters: [{ title: 'Open', start: 0 }, { title: 'The middle', start: 40 }],
  captions: [{ id: 'a', text: 'First line.', start: 0, end: 20 }, { id: 'b', text: 'Second line.', start: 20, end: 100 }],
  captionTiming: 'estimated', guide: '# One: by hand\n\n1. Do this.\n',
};
const manifest: Manifest = { inputs: '', areas: ['A'], demos: [demo, { ...demo, slug: 'two', title: 'Two', video: null, captions: [], captionTiming: 'none' }] };

let time = 0;
let canPlay: MockInstance<HTMLMediaElement['canPlayType']>;
let play: MockInstance<HTMLMediaElement['play']>;
beforeEach(() => {
  time = 0;
  canPlay = vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('probably');
  play = vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
  // jsdom has no media playback: back currentTime and duration with plain values.
  Object.defineProperty(HTMLMediaElement.prototype, 'currentTime', { configurable: true, get: () => time, set: (v: number) => { time = v; } });
  Object.defineProperty(HTMLMediaElement.prototype, 'duration', { configurable: true, get: () => 100 });
  Object.defineProperty(HTMLMediaElement.prototype, 'readyState', { configurable: true, get: () => 4 });
});
afterEach(() => { cleanup(); localStorage.clear(); });

const video = () => { const v = document.querySelector('video'); if (!v) throw new Error('no video'); return v; };
const at = (t: number) => { time = t; fireEvent.timeUpdate(video()); };

describe('Player', () => {
  it('shows the caption for the current time and follows it', () => {
    render(<Player manifest={manifest} demo={demo} startAt={null} tab={null} />);
    at(5);
    expect(screen.getByTestId('caption').textContent).toBe('First line.');
    at(25);
    expect(screen.getByTestId('caption').textContent).toBe('Second line.');
  });

  it('seeks when a chapter is clicked and marks it current', () => {
    render(<Player manifest={manifest} demo={demo} startAt={null} tab={null} />);
    fireEvent.click(screen.getByRole('button', { name: /The middle/ }));
    expect(time).toBe(40);
    expect(screen.getByRole('button', { name: /The middle/ }).getAttribute('aria-current')).toBe('true');
  });

  it('starts at the deep-link time once the video has loaded', () => {
    render(<Player manifest={manifest} demo={demo} startAt={83} tab={null} />);
    fireEvent.loadedMetadata(video());
    expect(time).toBe(83);
  });

  it('handles the keyboard: l, j, arrows, c, m, k and Space', () => {
    render(<Player manifest={manifest} demo={demo} startAt={null} tab={null} />);
    at(30);
    fireEvent.keyDown(document.body, { key: 'l' });
    expect(time).toBe(40);
    fireEvent.keyDown(document.body, { key: 'j' });
    fireEvent.keyDown(document.body, { key: 'ArrowLeft' });
    expect(time).toBe(25);
    fireEvent.keyDown(document.body, { key: 'c' });
    expect(screen.queryByTestId('caption')).toBeNull();
    expect(screen.getByRole('button', { name: 'Captions' }).getAttribute('aria-pressed')).toBe('false');
    fireEvent.keyDown(document.body, { key: 'm' });
    expect(video().muted).toBe(true);
    fireEvent.keyDown(document.body, { key: 'ArrowDown' });
    expect(video().volume).toBeCloseTo(0.9);
    expect(JSON.parse(localStorage.getItem('synapse-demo-player:prefs') ?? '{}')).toMatchObject({ captions: false, volume: 0.9 });
    const paused = vi.spyOn(HTMLMediaElement.prototype, 'paused', 'get').mockReturnValue(true);
    fireEvent.keyDown(document.body, { key: ' ' });
    fireEvent.keyDown(document.body, { key: 'k' });
    expect(play).toHaveBeenCalledTimes(2);
    paused.mockRestore();
  });

  it('moves 5 s on arrows with the seek slider focused, and leaves the volume slider its own arrows', () => {
    render(<Player manifest={manifest} demo={demo} startAt={null} tab={null} />);
    at(30);
    const seek = screen.getByRole('slider', { name: 'Seek' });
    seek.focus();
    fireEvent.keyDown(seek, { key: 'ArrowRight' });
    expect(time).toBe(35);
    const volume = screen.getByRole('slider', { name: 'Volume' });
    fireEvent.keyDown(volume, { key: 'ArrowRight' });
    expect(time).toBe(35);
  });

  it('reaches every tab with the keyboard', async () => {
    const user = userEvent.setup();
    render(<Player manifest={manifest} demo={demo} startAt={null} tab={null} />);
    const guide = screen.getByRole('tab', { name: 'Redo it yourself' });
    expect(guide.tabIndex).toBe(0);
    guide.focus();
    await user.keyboard('{Enter}');
    expect(guide.getAttribute('aria-selected')).toBe('true');
    expect(screen.getByRole('heading', { name: 'One: by hand' })).toBeTruthy();
  });

  it('opens the next recorded demo when this one ends, if autoplay is on', () => {
    const next = { ...demo, slug: 'three', title: 'Three' };
    const m: Manifest = { ...manifest, demos: [...manifest.demos, next] };
    render(<Player manifest={m} demo={demo} startAt={null} tab={null} />);
    fireEvent.ended(video());
    expect(window.location.hash).toBe('');
    fireEvent.click(screen.getByRole('checkbox', { name: /Play the next demo.*Three/ }));
    fireEvent.ended(video());
    expect(window.location.hash).toBe('#/demo/three');
    window.location.hash = '';
  });

  it('leaves Space to a focused button', () => {
    render(<Player manifest={manifest} demo={demo} startAt={null} tab={null} />);
    const btn = screen.getByRole('button', { name: 'Captions' });
    btn.focus();
    fireEvent.keyDown(btn, { key: ' ' });
    expect(play).not.toHaveBeenCalled();
  });

  it('says when a demo has no video and opens the guide', () => {
    render(<Player manifest={manifest} demo={{ ...demo, slug: 'two', title: 'Two', video: null, captions: [], captionTiming: 'none' }} startAt={null} tab={null} />);
    expect(screen.getByText('Not recorded yet.')).toBeTruthy();
    expect(document.querySelector('video')).toBeNull();
    expect(screen.getByRole('tab', { name: 'Redo it yourself' }).getAttribute('aria-selected')).toBe('true');
    expect(screen.getByRole('heading', { name: 'One: by hand' })).toBeTruthy();
  });

  it('names Opus in MP4 and the Safari caveat when the codec is unsupported', () => {
    canPlay.mockReturnValue('');
    render(<Player manifest={manifest} demo={demo} startAt={null} tab={null} />);
    expect(screen.getByRole('alert').textContent).toMatch(/Opus audio in an MP4.*Safari and QuickTime/);
  });

  it('says the file is missing when the video fails to load', () => {
    render(<Player manifest={manifest} demo={demo} startAt={null} tab={null} />);
    act(() => { fireEvent.error(video()); });
    expect(screen.getByRole('alert').textContent).toMatch(/one\/one-demo\.mp4 is missing/);
    expect(screen.getAllByRole('link', { name: /guide/ }).length).toBeGreaterThan(0);
  });
});

describe('Markdown', () => {
  it('shows raw HTML as text and links only safe targets', () => {
    const { container } = render(<Markdown source={'<img src=x onerror=alert(1)> [a](javascript:alert(1)) [b](https://example.com) [c](../other/GUIDE.md) [d](../demo.md)'} />);
    expect(container.querySelector('img')).toBeNull();
    expect(container.textContent).toContain('<img src=x onerror=alert(1)>');
    const hrefs = [...container.querySelectorAll('a')].map((a) => a.getAttribute('href'));
    expect(hrefs).toEqual(['https://example.com', '#/demo/other?tab=guide']);
  });
  it('renders tables, lists and code', () => {
    const { container } = render(<Markdown source={'| A | B |\n|---|---|\n| 1 | `x` |\n\n1. one\n   more\n2. two\n\n```sh\nnpm test\n```\n'} />);
    expect(container.querySelectorAll('td')).toHaveLength(2);
    expect(container.querySelector('ol')?.textContent).toBe('one moretwo');
    expect(container.querySelector('pre code')?.textContent).toBe('npm test');
  });
});
