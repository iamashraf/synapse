import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import { Library } from './Library.tsx';
import { Player } from './Player.tsx';
import type { Demo, Manifest } from './types.ts';

const demo: Demo = { file: 'one.mp4', title: 'One', duration: 100 };
const manifest: Manifest = { inputs: '', demos: [demo, { file: 'two.mp4', title: 'Two' }] };

let time = 0;
let canPlay: MockInstance<HTMLMediaElement['canPlayType']>;
let play: MockInstance<HTMLMediaElement['play']>;
beforeEach(() => {
  time = 0;
  canPlay = vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('probably');
  play = vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
  Object.defineProperty(HTMLMediaElement.prototype, 'currentTime', { configurable: true, get: () => time, set: (v: number) => { time = v; } });
  Object.defineProperty(HTMLMediaElement.prototype, 'duration', { configurable: true, get: () => 100 });
  Object.defineProperty(HTMLMediaElement.prototype, 'readyState', { configurable: true, get: () => 4 });
});
afterEach(() => { cleanup(); localStorage.clear(); });

const video = () => { const v = document.querySelector('video'); if (!v) throw new Error('no video'); return v; };
const at = (t: number) => { time = t; fireEvent.timeUpdate(video()); };

describe('Player', () => {
  it('starts at the deep-link time once the video has loaded', () => {
    render(<Player manifest={manifest} demo={demo} startAt={83} />);
    fireEvent.loadedMetadata(video());
    expect(time).toBe(83);
  });

  it('handles the keyboard: l, j, arrows, m, k and Space', () => {
    render(<Player manifest={manifest} demo={demo} startAt={null} />);
    at(30);
    fireEvent.keyDown(document.body, { key: 'l' });
    expect(time).toBe(40);
    fireEvent.keyDown(document.body, { key: 'j' });
    fireEvent.keyDown(document.body, { key: 'ArrowLeft' });
    expect(time).toBe(25);
    fireEvent.keyDown(document.body, { key: 'm' });
    expect(video().muted).toBe(true);
    fireEvent.keyDown(document.body, { key: 'ArrowDown' });
    expect(video().volume).toBeCloseTo(0.9);
    expect(JSON.parse(localStorage.getItem('synapse-demo-player:prefs') ?? '{}')).toMatchObject({ volume: 0.9 });
    const paused = vi.spyOn(HTMLMediaElement.prototype, 'paused', 'get').mockReturnValue(true);
    fireEvent.keyDown(document.body, { key: ' ' });
    fireEvent.keyDown(document.body, { key: 'k' });
    expect(play).toHaveBeenCalledTimes(2);
    paused.mockRestore();
  });

  it('moves 5 s on arrows with the seek slider focused, and leaves the volume slider its own arrows', () => {
    render(<Player manifest={manifest} demo={demo} startAt={null} />);
    at(30);
    const seek = screen.getByRole('slider', { name: 'Seek' });
    seek.focus();
    fireEvent.keyDown(seek, { key: 'ArrowRight' });
    expect(time).toBe(35);
    const volume = screen.getByRole('slider', { name: 'Volume' });
    fireEvent.keyDown(volume, { key: 'ArrowRight' });
    expect(time).toBe(35);
  });

  it('opens the next recorded demo when this one ends, if autoplay is on', () => {
    render(<Player manifest={manifest} demo={demo} startAt={null} />);
    fireEvent.ended(video());
    expect(window.location.hash).toBe('');
    fireEvent.click(screen.getByRole('checkbox', { name: /Play the next demo.*Two/ }));
    fireEvent.ended(video());
    expect(window.location.hash).toBe('#/demo/two');
    window.location.hash = '';
  });

  it('leaves Space to a focused button', () => {
    render(<Player manifest={manifest} demo={demo} startAt={null} />);
    const btn = screen.getByRole('button', { name: 'Mute (m)' });
    btn.focus();
    fireEvent.keyDown(btn, { key: ' ' });
    expect(play).not.toHaveBeenCalled();
  });

  it('names Opus in MP4 and the Safari caveat when the codec is unsupported', () => {
    canPlay.mockReturnValue('');
    render(<Player manifest={manifest} demo={demo} startAt={null} />);
    expect(screen.getByRole('alert').textContent).toMatch(/Opus audio in an MP4.*Safari and QuickTime/);
  });

  it('says the file is missing when the video fails to load', () => {
    render(<Player manifest={manifest} demo={demo} startAt={null} />);
    act(() => { fireEvent.error(video()); });
    expect(screen.getByRole('alert').textContent).toMatch(/one\.mp4 is missing/);
  });
});

describe('Library', () => {
  it('lists each video by its title and links it by file name', () => {
    render(<Library manifest={manifest} />);
    expect(screen.getByRole('link', { name: /One.*Video, 1:40/ }).getAttribute('href')).toBe('#/demo/one');
    expect(screen.getByRole('link', { name: /Two/ }).getAttribute('href')).toBe('#/demo/two');
  });
});
